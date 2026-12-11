# Entra Group Membership Sync: Specification

## Status and version

- **Status:** Draft for implementation review, December 9, 2026.
- **Application baseline:** **1.0.127** (`origin/Development` at `13dc74cd3`). Every work package that changes code bumps the patch version.
- **Tracking:** [issue #2156](https://github.com/microsoft/simplechat/issues/2156)
- **Branch:** `feature/entra-group-membership-sync`
- **Proposal:** [ENTRA_GROUP_MEMBERSHIP_SYNC_PLAN.md](./ENTRA_GROUP_MEMBERSHIP_SYNC_PLAN.md), revision 5, records the options and the reasoning. Where it and this specification differ, this specification wins.
- **Implementation plan:** [ENTRA_GROUP_MEMBERSHIP_SYNC_IMPLEMENTATION_PLAN.md](./ENTRA_GROUP_MEMBERSHIP_SYNC_IMPLEMENTATION_PLAN.md) breaks this specification into work packages.
- **Requirement words:** MUST, MUST NOT, SHOULD, and MAY are used as in RFC 2119. Names marked *(new)* don't exist yet.

## Problem

Group workspace membership is maintained by hand and stored on one Cosmos DB document per workspace. Organizations already manage team membership in Microsoft Entra ID, often synced from on-premises Active Directory, so workspace owners repeat that work and membership drifts. Organization-wide workspaces can't be represented at all: the workspace document's 2 MB limit, which it shares with an inline logo of up to 1 MB, holds roughly 5,000 members.

## Goals

| ID | Goal |
|---|---|
| G1 | Admins approve Entra groups for use in SimpleChat and choose which workspaces may use each one. |
| G2 | Workspace Owners and Admins attach approved groups and request new ones. Requests can't be used to discover groups. |
| G3 | Direct user members of an attached group become workspace members with the User role, after approval when the attachment requires it. Members of nested groups never do. |
| G4 | A workspace can reach 50,000 members through synced groups. |
| G5 | Each synced group's membership is stored once, however many workspaces attach it. |
| G6 | People added by hand are never changed by a sync, and people removed by hand are never brought back by one. |
| G7 | Detaching or retiring a group either removes the people it brought in or leaves them in place, labeled with the group. |
| G8 | Admins control the feature switch, intervals, approval modes, directory read mode, and safety limits. |
| G9 | An access check costs at most six small direct reads, and none for workspaces without attached groups or kept members. |
| G10 | It works in Azure Commercial and Azure Government. |

## Non-goals

- Members of nested groups.
- Writing anything to Entra ID.
- Granting Admin or DocumentManager through a group.
- Personal and public workspaces.
- Real-time updates.
- Changes to sign-in or app roles.
- New screens in the classic interface.
- Moving hand-added members off the workspace document. That's deferred; see [Out of scope and follow-ups](#out-of-scope-and-follow-ups).

## Terminology

| Term | Meaning |
|---|---|
| Entra group | A Microsoft Entra ID group, identified by its object ID. |
| Synced group *(new)* | An Entra group approved for SimpleChat, stored in `synced_groups`. |
| Catalog | All synced groups. |
| Availability | The workspaces allowed to attach a synced group, stored as a governance item policy. |
| Attachment *(new)* | An entry in a workspace's `membership_sync.attachments` that links it to a synced group or a frozen list. |
| Synced list | A synced group's member list: `member_lists` partition `synced:<synced_group_id>`. |
| Frozen list | A member list that no longer follows Entra: partition `frozen:<frozen_list_id>`, created when a group is detached with Leave in place. |
| Frozen in place | A retired synced group whose list stays attached without syncing. |
| Own list | A workspace's own records: partition `own:<workspace_id>`, holding kept members, individual decisions, and exclusions. |
| Stored member | A member on the workspace document: `owner`, `users[]`, `admins`, or `documentManagers`. |
| Kept member | A person kept in a workspace after it declined their removal. Labeled with the group they came from. |
| Addition mode, removal mode | Per attachment: `automatic` or `approval_required`. |
| Approval mark | `additions_approved_through` or `removals_approved_through` on an attachment. The addition mark approves people still in the group whose join time is at or before it; the removal mark approves the removal of people whose leave time is at or before it. |
| Episode | One continuous stay in an Entra group, starting at the list record's `joined_at`. A rejoin starts a new episode. |
| Individual decision | An approval or a decline for one person on one attachment for one episode, stored in the own list. |
| Pending | A person in an attached synced list whose addition isn't approved or declined. Not a member. |
| Leaving | A synced-list record with `left_at` set: the person left the Entra group while some attached workspace requires removal approval. |
| Exclusion | A record that a person was removed from, or left, a workspace while an attached source would otherwise make them a member. |
| Directory read mode | `least_privilege` or `filtering`. Decides which Graph user permission is needed and whether disabled accounts and guests are filtered. |
| Index | `memberships_by_user`: which lists each person is on. Used only to find candidate workspaces. |
| Review hold | A sync run that would remove too many people and waits for an admin. |

## Confirmed decisions

| Decision | Value | Source |
|---|---|---|
| Where synced groups are managed | Control Center | Proposal |
| Who requests and attaches groups | Workspace Owners and Admins | Proposal |
| Who approves group requests | Admin or ControlCenterAdmin, never the requester | Proposal |
| Who approves people | Workspace Owners and Admins; Admins and ControlCenterAdmins from Control Center | Revision 4 |
| Availability at approval | All workspaces or a list; requesting workspace pre-selected; warning when all workspaces is chosen for a large group | Revision 4 |
| Default addition mode | `approval_required` | Revision 4, confirmed December 9 |
| Default removal mode | `automatic` | Revision 4 |
| Declining a removal | Keeps the person as a kept member | Revision 4 |
| Exclusions | Per workspace; never cleared by a sync; bringing someone back needs a comment | Revision 4 |
| Authority for access | The workspace document and the member lists; the index only finds candidates | Revision 4 |
| Directory read mode | Admins choose exactly one: least privilege or filtering | December 9 |
| Leave in place | Keeps the label "From <group>, left in place on <date>" | December 9 |
| Hand-added members | Stay on the workspace document, limited to roughly 5,000; moving them is deferred | December 9 |
| Interface | Modern (v2) only; classic pages show a notice | December 9 |
| Capacity | 50,000 members per workspace, enforced by a cap | Revision 4 |
| Sync interval | 60 minutes by default, 15-minute minimum, plus Sync now | Agreed |
| Review threshold | More than 25% of a group's members, and at least 10 people | Revision 4 |
| Request expiry | 14 days | December 9 |
| Bulk-action cap | 500 | December 9 |
| Locked or inactive workspaces | Attaching waits; detaching is allowed; attached groups keep following Entra | December 9 |
| Turning the feature off | Syncing pauses and current membership stays | Agreed |
| Allowed group types | Security groups and Microsoft 365 groups; no distribution lists or hidden-membership groups | Agreed |
| Attachment limit | 5 per workspace, synced groups and frozen lists together | Revision 4 |
| Membership cache | 60 seconds; cleared on the handling server after an edit | Revision 4 |
| Today's member list routes | Keep checking stored roles; members through Entra groups, frozen lists, or kept records use the member source APIs | December 10 |

## Architecture overview

| Component | File | Responsibility |
|---|---|---|
| Membership module *(new)* | `application/single_app/functions_workspace_membership.py` | The only code that reads the workspace document's membership fields. Decides access, lists members per source, counts, and finds a person's workspaces. |
| Store *(new)* | `application/single_app/functions_membership_sync_store.py` | All reads and writes for the four new containers. |
| Directory client *(new)* | `application/single_app/functions_entra_directory.py` | Microsoft Graph calls, the credential, throttling, and directory read modes. |
| Sync engine *(new)* | `application/single_app/functions_membership_sync_engine.py` | Runs one synced group, plus the scheduler loop entry point. |
| Catalog *(new)* | `application/single_app/functions_membership_sync_catalog.py` | Synced groups, availability, requests, lookups, and retirement. |
| Workspace operations *(new)* | `application/single_app/functions_membership_sync_workspace.py` | Attachments, approval modes and decisions, exclusions, exits, and frozen lists. |
| Control Center routes *(new)* | `application/single_app/route_backend_control_center_synced_groups.py` | Admin APIs. |
| Workspace routes *(new)* | `application/single_app/route_backend_group_entra_groups.py` | Workspace Owner and Admin APIs. |
| Member source routes | `application/single_app/route_backend_group_membership.py` | Two new read routes for per-source member lists. |
| Modern UI | `application/v2_ui/src/...` | A Control Center section, a workspace section, the per-source member list, and approvals items. |

The flow:

1. An admin creates a synced group, directly or by approving a request, and sets its availability.
2. A workspace Owner or Admin, or an admin, attaches it. The attachment is written to the workspace document.
3. The scheduler runs the synced group. It reads Graph, writes changes to the synced list and the index, and updates waiting counts and approvals items.
4. An access check reads the workspace document, which the caller has already loaded, then at most one own-list record and one record per attachment.

## Data model

### Containers

| Container *(new)* | Config attribute *(new)* | Partition key | Holds |
|---|---|---|---|
| `synced_groups` | `cosmos_synced_groups_container` | `/synced_group_id` | Synced group records, attachment index records, and maintenance jobs |
| `member_lists` | `cosmos_member_lists_container` | `/list_id` | List metadata and one record per person per list |
| `memberships_by_user` | `cosmos_memberships_by_user_container` | `/user_id` | The index: one record per person per list |
| `synced_group_runs` | `cosmos_synced_group_runs_container` | `/synced_group_id` | Run records and change chunks, each with a TTL |

- All four MUST be created the same way as the File Sync containers in `config.py`.
- All four MUST be listed in every deployer (Bicep, Terraform, and Azure CLI).
- All four MUST be registered in `functions_data_management.py` for export and migration.
- `synced_group_runs` MUST be created with TTL enabled and no default expiry (`default_ttl=-1`), so each record carries its own `ttl`.

### Identifiers

- `synced_group_id`, `attachment_id`, `frozen_list_id`, and `run_id` are new GUID strings.
- `list_id` is `synced:<synced_group_id>`, `frozen:<frozen_list_id>`, or `own:<workspace_id>`.
- Person records in `member_lists` use the person's Entra object ID as `id`. It's the same value SimpleChat already stores as `userId`.
- Every list partition has one metadata record whose `id` is `__list__`.

### Synced group record

Container `synced_groups`, `type: "synced_group"`.

| Field | Type | Notes |
|---|---|---|
| `id`, `synced_group_id` | string | The same GUID |
| `type` | string | `synced_group` |
| `entra_group_id` | string | Entra object ID. Unique across synced groups that aren't retired. |
| `display_name` | string | Refreshed each run |
| `group_kind` | string | `security` or `microsoft365` |
| `status` | string | `active`, `paused`, `retiring`, `retired`, or `retired_frozen`. Only `active` groups run or can be attached. |
| `interval_minutes` | int | At least `group_membership_sync_min_interval_minutes` |
| `approval_required` | bool | Admin override: every attachment must use `approval_required` additions |
| `allow_guests` | bool | Applied only in filtering mode |
| `member_count` | int | Records in the synced list without `left_at` |
| `next_run_at` | ISO time | When the scheduler should run it next |
| `last_run` | object | `run_id`, `status`, `started_at`, `completed_at`, `error_code`, `counts` |
| `last_success_at` | ISO time | Used for stale alerts |
| `review_hold` | object or null | `run_id`, `reason` (`threshold` or `group_missing`), `would_remove`, `created_at`, `apply_requested_at`, `apply_requested_by` |
| `stale_alerted_at` | ISO time or null | Set when a stale alert is sent; cleared by the next successful run |
| `index_repair_due` | bool | Set when a run fails after it starts writing; the next run starts with a full index repair |
| `pending_availability` | object or null | A narrowed availability policy, applied once the exits it needs have finished |
| `created_by`, `created_at`, `updated_by`, `updated_at` | | |
| `retired_by`, `retired_at`, `retire_exit` | | `retire_exit` is `remove` or `leave_in_place` |

### Attachment index record

Container `synced_groups`, `type: "attachment_index"`, `id: "workspace:<workspace_id>"`. There's one for each workspace that attaches the synced group.

Fields: `synced_group_id`, `workspace_id`, `attachment_id`, `removal_mode`, `waiting_additions`, `waiting_removals`, `last_reconciled_at`.

The workspace document stays the authority. Each run corrects these records against it.

- **Write order:** attaching writes the attachment index record before the workspace document. Detaching removes the attachment from the workspace document before it deletes the index record. A failure between the two writes leaves only an index record without an attachment, which the next run removes.

### Maintenance job record

Work that copies or deletes many records runs in the background as a maintenance job, never inside a request.

Container `synced_groups`, `type: "maintenance_job"`, partition value `synced_group_id: "__maintenance__"`, `id: "job:<job_id>"`.

| Field | Notes |
|---|---|
| `job_id` | GUID |
| `kind` | `detach_leave_in_place`, `attachment_cleanup`, `retire_remove`, `retire_leave_in_place`, or `workspace_cleanup` |
| `synced_group_id`, `workspace_id`, `attachment_id`, `frozen_list_id` | As the kind needs |
| `attachments` | `workspace_cleanup` only: a copy of `membership_sync.attachments`, taken when the workspace was deleted |
| `phase`, `continuation` | Progress, saved after each slice so the job resumes after a restart |
| `requested_by`, `requested_at`, `updated_at` | |

[Exits and frozen lists](#exits-and-frozen-lists) describes what each kind does.

### Member list records

Container `member_lists`.

**Metadata record** (`id: "__list__"`, `type: "list_meta"`): `list_id`, `kind` (`synced`, `frozen`, or `own`), `label`, `source_synced_group_id`, `workspace_id` (frozen and own lists), `member_count`, `created_at`, `updated_at`.
- Own lists don't keep `member_count`. The number of kept members comes from a count query on the own-list partition.
- Own lists also carry `over_cap_alerted_at`, the last time the workspace's over-cap alert was sent.

**Synced and frozen person records** (`type: "list_member"`): `id` (user ID), `list_id`, `user_id`, `display_name`, `email`, `joined_at`, `left_at`, `updated_at`.
- `email` is Graph's `mail`, falling back to `userPrincipalName`.
- `joined_at` is when the person's current episode began. Every join, including a rejoin, starts a new episode; see [Run steps](#run-steps).
- `left_at` is used only in synced lists, and is null unless the person is leaving.

**Own-list person records** (`type: "own_member"`): at most one per person per workspace.

```json
{
  "id": "<user id>",
  "list_id": "own:<workspace id>",
  "type": "own_member",
  "user_id": "<user id>",
  "display_name": "Jordan Lee",
  "email": "jordan.lee@contoso.com",
  "kept": {
    "source_synced_group_id": "<synced group id>",
    "label": "From Finance Analysts",
    "since": "2026-12-09T15:00:00Z",
    "decided_by": "<user id>"
  },
  "exclusion": null,
  "decisions": {
    "<attachment id>": {
      "addition": "approved",
      "addition_joined_at": "2026-12-01T10:00:00Z",
      "addition_at": "2026-12-09T15:00:00Z",
      "addition_by": "<user id>",
      "removal": null,
      "removal_left_at": null,
      "removal_at": null,
      "removal_by": null
    }
  },
  "updated_at": "2026-12-09T15:00:00Z"
}
```

- `exclusion`, when set, is `{ "kind": "removed" | "left", "by_user_id", "at", "reason" }`.
- `kept` and `exclusion` MUST NOT both be set. Removing a kept member clears `kept` and sets `exclusion`.
- **Episodes:** an addition decision applies only while `addition_joined_at` equals the list record's `joined_at`. A removal decision applies only while `removal_left_at` equals the record's `left_at`. `addition_by` and `removal_by` are `system` when the sync records a decision.
- **Concurrent writes:** own-list records MUST be changed with an ETag-guarded read, change, and replace, or a conditional create, retried against fresh state on conflict. A writer MUST NOT overwrite fields it didn't change.
- A record with no `kept`, no `exclusion`, and no `decisions` MUST be deleted.
- An attachment's decisions are deleted in the background after the attachment is removed. Attachment IDs are never reused, so leftover decisions grant nothing.

### Index records

Container `memberships_by_user`, `id` = `list_id`.

Fields: `user_id`, `list_kind` (`synced`, `frozen`, or `kept`), `synced_group_id`, `frozen_list_id`, `workspace_id` (frozen and kept), `updated_at`.

- Index records are written for synced and frozen list members and for kept members.
- The index MUST NOT be used to grant access.

### Run records

Container `synced_group_runs`.

- **Run record** (`type: "run"`, `id` = `run_id`): `synced_group_id`, `trigger` (`scheduled`, `sync_now`, or `hold_applied`), `status` (`succeeded`, `failed`, `held`, or `skipped`), `started_at`, `completed_at`, `directory_read_mode`, `error_code`, and `ttl`. It also holds `counts`: `graph_objects`, `users`, `nested_groups`, `other_objects`, `skipped_disabled`, `skipped_guests`, `joined`, `rejoined`, `left`, and `deleted`.
- **Change chunk** (`type: "run_changes"`): `run_id`, `change` (`joined`, `rejoined`, `left`, or `held_left`), `user_ids` (at most 1,000 per chunk), `ttl`. A held run stores the people it would remove as `held_left` chunks.
- `ttl` is `group_membership_sync_run_history_days` × 86,400.

### Workspace document field

```json
"membership_sync": {
  "attachments": [
    {
      "attachment_id": "<guid>",
      "kind": "synced",
      "list_id": "synced:<synced group id>",
      "synced_group_id": "<synced group id>",
      "label": "Finance Analysts",
      "addition_mode": "approval_required",
      "removal_mode": "automatic",
      "additions_approved_through": null,
      "removals_approved_through": null,
      "frozen_in_place": false,
      "pending_exit": null,
      "attached_by": "<user id>",
      "attached_at": "2026-12-09T15:00:00Z"
    }
  ],
  "has_kept_members": false,
  "updated_at": "2026-12-09T15:00:00Z"
}
```

- **Frozen attachments** use `kind: "frozen"` and `list_id: "frozen:<frozen_list_id>"`, and carry `frozen_list_id`. They keep `synced_group_id` as the source and have no modes or marks.
- **Limit:** at most `group_membership_sync_max_attached_groups` attachments.
- **Pending exits:** `pending_exit` is `{ "exit", "job_id", "frozen_list_id" }` while a Leave in place copy runs. The attachment can't be changed or detached again until the job finishes.
- **Kept members:** `has_kept_members` MUST be set to true before any `kept` is written, and cleared only after a count query finds no kept members.
- **Writes:** every change MUST go through `update_group_document_with_etag_guard` and set `updated_at`.
- **Missing field:** if `membership_sync` is missing, the workspace has no attachments and no kept members.

### Availability policy

- **Policy type:** availability is a governance item policy with entity type `synced_group` *(new; add it to `DEFAULT_ITEM_POLICY_ENTITY_TYPES` in `functions_governance.py`)*. `item_id` is the `synced_group_id`.
- **Fields:** `allow_all`, `allowed_groups` (workspace IDs), and `denied_groups`. `allowed_users` and `denied_users` MUST stay empty.
- **Writing:** policies are written with `upsert_item_policy`, using `system_managed: true` and `managed_by: "group_membership_sync"`, so the governance admin page can't edit them.
- **Evaluation:** the workspace is the principal. A workspace is allowed when no policy for the item denies `{workspace_id}` and at least one allows it (`policy_allows_principal(policy, "", {workspace_id})`).

### Approval items

Stored in the existing approvals container.

| Request type *(new)* | Created by | `group_id` | Approvers | Expiry |
|---|---|---|---|---|
| `synced_group_request` | A workspace Owner or Admin | The requesting workspace | Admin or ControlCenterAdmin; never the requester | `group_membership_sync_request_expiry_days` |
| `synced_group_waiting` | The sync (`requester_id: "system"`) | The workspace | The workspace's Owner and Admins; Admin or ControlCenterAdmin | Never |

- There's one `synced_group_waiting` item per workspace per synced group.
- Its metadata is `synced_group_id`, `attachment_id`, `label`, `waiting_additions`, and `waiting_removals`.
- It closes automatically when both counts reach zero.
- **Expiry:** `create_approval_request` sets `expires_at` and `ttl` from the type's expiry. `synced_group_waiting` items use `expires_at: null` and `ttl: -1`. `auto_deny_expired_approvals` MUST skip items without `expires_at`.
- **Workspace Owners:** a workspace Owner MUST NOT be able to approve a `synced_group_request`, even though the item's `group_owner_id` names them.
- **Generic approval routes:** the generic approve routes MUST refuse both types. The generic deny routes MUST refuse `synced_group_waiting`, and allow a `synced_group_request` to be denied only by its requester, as a cancellation. Admins resolve and deny requests through the [Control Center APIs](#control-center-apis); waiting people are decided through the [Workspace APIs](#workspace-apis).

## Access rule

### Order

`resolve_workspace_access(group_doc, user_id)` *(new)* returns `(role, source)`:

```text
1. owner.id == user_id                                   -> ("Owner", "owner")
2. stored role from admins, documentManagers, users      -> (role, "stored")
3. ms = group_doc.membership_sync
   if no attachments and not ms.has_kept_members        -> (None, "none")         # no reads
4. own = member_lists[own:<workspace_id>][user_id]       # read 1
5. if own.exclusion                                      -> (None, "excluded")
6. if own.kept                                           -> ("User", "kept")
7. for att in attachments (at most 5):                   # reads 2 to 6
     if att.kind == "synced" and not available(att.synced_group_id, workspace_id): continue
     rec = member_lists[att.list_id][user_id]
     if rec is None: continue
     if att.kind == "frozen": return ("User", att.attachment_id)
     d = own.decisions[att.attachment_id] if present, else empty
     if rec.left_at and removal_approved(att, rec, d): continue
     if addition_approved(att, rec, d): return ("User", att.attachment_id)
8.                                                       -> (None, "none")
```

- **Approved addition.** `addition_approved` checks these in order, counting only decisions for the current episode (`d.addition_joined_at == rec.joined_at`):
  1. `d.addition == "declined"`: false. An explicit decline wins over the mode and the mark.
  2. `d.addition == "approved"`: true.
  3. `att.addition_mode == "automatic"`: true.
  4. `rec.left_at` is set: false. Marks never admit a leaving record. When a person leaves, the sync records an individual approval wherever a mark had admitted them; see [Run steps](#run-steps).
  5. Otherwise: `att.additions_approved_through` is set and `rec.joined_at <= att.additions_approved_through`.
- **Approved removal.** `removal_approved` is true when any of these holds:
  - `att.removal_mode == "automatic"`;
  - `d.removal == "approved"` and `d.removal_left_at == rec.left_at`;
  - `att.removals_approved_through` is set and `rec.left_at <= att.removals_approved_through`.
- **Declined removals:** a declined removal never reaches step 7, because declining sets `own.kept` (step 6).
- **Frozen in place:** a retired group's attachments are evaluated like any other synced attachment. Freezing stops runs and new removal decisions; it never re-admits anyone.
- **Exclusions:** an exclusion (step 5) blocks attached sources and kept membership, but never stored membership (steps 1 and 2). Adding someone by hand clears their exclusion.

### Reads and caching

- **Point reads only:** steps 4 and 7 are point reads (`read_item` by `id` and partition key), never queries. That's at most six reads per check, at 1 RU each whether or not the record exists. Availability policies come from the governance cache.
- **Parallel reads:** Phase 0 measured about 20 ms of server time per point read on a serverless account, so six sequential reads take over 100 ms. The module SHOULD issue step 7's reads concurrently, then evaluate the results in attachment order, so the same attachment is reported as the source.
- **Request cache:** the membership module MUST memoize results for the request (Flask `g`).
- **Process cache:** it MUST also cache results in the process for `group_membership_sync_cache_seconds`, keyed by workspace ID, user ID, and `membership_sync.updated_at`. Changing attachments, modes, or marks therefore changes the key.
- **Clearing on edit:** any change made in SimpleChat that affects a person's access in a workspace MUST clear that person's cached entries for that workspace on the server that handled it. Other servers MAY serve the old result until the cache time passes.

### Failure behavior

- **A failed read:** if a read fails with anything other than not-found, that source grants nothing for this check. The module logs a warning with the workspace ID and source, never sending the exception text to a client.
- **A failed own-list read:** if read 1 fails, steps 5 to 7 grant nothing, because exclusions and decisions can't be checked.
- **Stored members:** steps 1 and 2 are unaffected by failures.
- **Feature switch off:** steps 3 to 7 still run when `enable_group_membership_sync` is off, because turning the feature off keeps current membership.

### Effective and stored roles

- **Effective result:** `get_user_role_in_group`, `is_user_in_group`, `assert_group_role`, `require_active_group`, and `get_optional_active_group` MUST use the effective result.
- **Stored result:** code that edits the stored arrays MUST use the stored-only role (steps 1 and 2) through membership-module helpers.

### Finding a person's workspaces

`list_user_workspace_ids(user_id)` *(new)*:

1. Run the existing stored-membership query, now built by the membership module.
2. Query the person's index partition.
   - For synced lists, read that synced group's attachment index records to get workspace IDs.
   - For frozen and kept records, use `workspace_id`.
3. Read each candidate workspace document and confirm it with `resolve_workspace_access`. Candidates that fail are dropped, and stale index records are deleted as described in [Index repair](#index-repair).

Every "my workspaces" path MUST use this function:
- `get_user_groups`;
- `search_groups`;
- the group directory's `mine` view;
- Control Center user details.

Anything built on those paths inherits the change, including `get_user_governance_group_ids`.

The group directory MUST also report the caller's membership from this function in its `all` and `discover` views, because its query returns only the caller's stored entries and can't see synced access. A group the function returns where the caller holds no stored role is `member`, with `userRole` `User`: `mine` lists it, `discover` doesn't, and `hasLogo` follows. Stored roles and pending join requests are reported as today.

## Sync engine

### Scheduling and locks

- **Loop:** a scheduler loop *(new)*, `run_group_membership_sync_scheduler_loop`, is registered in `start_background_task_threads` in `background_tasks.py`. It ticks every 60 seconds and does nothing while `enable_group_membership_sync` is off.
- **Picking groups:** each tick takes the lock `group_membership_sync_scheduler_scan` (lease 300 seconds). It then selects synced groups that are `active`, have `next_run_at <= now`, and either have no `review_hold` or have one with `apply_requested_at` set: oldest first, at most 5 per tick.
- **Maintenance jobs:** each tick then works on up to 5 [maintenance jobs](#maintenance-job-record), oldest first, doing at most 2,000 writes per job before saving its progress. A job that changes a synced group's records takes that group's run lock for its slice.
- **Running a group:** each run takes the lock `group_membership_sync_run_<synced_group_id>` (lease 1,800 seconds). If it can't, it skips the group.
- **Lease renewal:** runs and job slices MUST renew their lock at least every 60 seconds with `renew_distributed_task_lock` *(new, in `background_tasks.py`)*, and stop writing if renewal fails. A 50,000-member first sync takes longer than one lease.
- **Next run:** after a run, `next_run_at` is the completion time plus `interval_minutes`, whatever the outcome.
- **Sync now** sets `next_run_at` to now and returns 202. The next tick picks it up.

### Run steps

1. **Load and reconcile.** Load the synced group and its attachment index records, read each attached workspace document, and correct the index records. A workspace that no longer has the attachment loses its index record.
2. **Read the group.** Call `GET /groups/{id}`.
   - A 404 stops the run and creates a review hold with reason `group_missing`.
   - A group that's now hidden-membership, or of a disallowed type, fails the run with `entra_group_not_allowed` and changes nothing.
3. **Read the members.** Read every page of direct members. Any failure fails the run with no writes.
4. **Filter.**
   - Keep `#microsoft.graph.user` objects. Count `#microsoft.graph.group` objects as nested groups, and anything else as other objects.
   - Every user MUST have non-null `displayName` and `userPrincipalName`. Without a user read permission, Graph still returns the members, but with only their IDs and no error. If any user lacks either field, the run fails with `directory_permission_missing` and writes nothing.
   - In filtering mode, every user MUST also have non-null `accountEnabled` and `userType`, under the same rule.
   - In filtering mode, drop users with `accountEnabled == false`, and drop users with `userType == "Guest"` unless `allow_guests` is true.
5. **Compare** with the synced list:
   - `joined`: not in the list;
   - `rejoined`: in the list with `left_at` set;
   - `left`: in the list without `left_at`, but not in the result;
   - `still_leaving`: still has `left_at` set and isn't in the result.
6. **Check for large removals.** Hold when `len(left) >= removal_review_min_count` and `len(left) / previous_active_count > removal_review_percent / 100`. A held run:
   - writes a run record with status `held`, and the people it would remove as `held_left` change chunks;
   - sets `review_hold`;
   - notifies admins;
   - changes nothing else.
7. **Write**, in this order:
   1. `joined`: upsert the list record with `joined_at` set to now, then the index record.
   2. `rejoined`: a rejoin starts a new episode.
      1. Choose the new `joined_at` (now).
      2. For each attached workspace where the person still has access through this attachment and the addition mode is `approval_required`, record an individual addition approval for the new episode (`addition_by: "system"`).
      3. Update the list record: set `joined_at`, and clear `left_at`.
   3. `left`:
      - If no attached workspace has `removal_mode == "approval_required"`, delete the index record, then the list record.
      - Otherwise, first record an individual addition approval for the current episode (`addition_by: "system"`) in each attached workspace whose modes are both `approval_required` and where only the addition mark admits the person. Then set `left_at` to now.
   4. `still_leaving`: delete the list and index records once no attached workspace still admits the person through this attachment: each has approved the removal, by mark or individual decision, declined it (which made the person a kept member there), or never admitted them.
   5. Refresh `display_name` and `email` where Graph returned new values.
8. **Update counts:** the synced group's `member_count` and list metadata, and each attachment index record's `waiting_additions` and `waiting_removals`.
9. **Update approvals.** Create, update, or close each workspace's `synced_group_waiting` item, and send a digest when a workspace's waiting count went up.
10. **Record the run.** Write the run record and change chunks, then update `last_run`, `last_success_at`, and `display_name`.

### Idempotency

- Writes are upserts or deletes by ID, in the order above. The comparison in step 5 is computed from what's stored, so the next run completes any run that stopped partway.
- **Repair after a failure:** a run that fails after step 7 begins sets `index_repair_due`. The next run starts with a full index repair, because a list record written without its index record wouldn't appear in the next comparison.
- List records are written before counts and approvals items. Counts can lag briefly, but access never depends on them.

### Review holds

- **Apply:** the request names the held `run_id`, and is refused with `review_hold_active` unless it matches `review_hold.run_id`.
  - It sets `review_hold.apply_requested_at`, `review_hold.apply_requested_by`, and `next_run_at` to now, and returns 202.
  - The next tick runs the group with trigger `hold_applied`. That run skips the review check only if everyone it would remove is in the held run's `held_left` chunks. Otherwise it replaces the hold with a new one.
  - A successful run clears the hold.
- **Discard:** clears the hold without changes, and sets `next_run_at` to now plus the interval.
- **Missing groups:** a `group_missing` hold can't be discarded while the group is still missing. Admins retire the synced group instead.

### Index repair

- Every run repairs the index records of the people it changed.
- Once a day per synced group, the first run after midnight UTC compares the synced list with the index records for that list and fixes differences.
- **Stale records found while listing.** When a candidate fails confirmation while a person's workspaces are listed, the module point-reads the record behind the index record: the list record for synced and frozen records, or the own-list record for kept records. If that record is missing, or the own-list record has no `kept`, the module deletes the index record. Index records never grant access, so deleting a stale one is always safe.

### Pacing

Writes MUST be paced: 50 per second per run by default, set by a module constant. Writes MUST retry Cosmos DB throttling (429) with the SDK's backoff.

- **Cost at the default pace:** Phase 0 measured about 8 RU per list or index write, so a run uses about 400 RU/s. A 50,000-member first sync is about 100,000 writes, roughly 790,000 RU over about 33 minutes.
- **Provisioned throughput:** deployments that provision throughput need that headroom on `member_lists` and `memberships_by_user`, or a lower pacing constant.

## Directory access

### Graph calls

| Purpose | Call | Notes |
|---|---|---|
| Group details | `GET /groups/{id}?$select=id,displayName,groupTypes,securityEnabled,mailEnabled,visibility` | Type and hidden-membership checks |
| Direct members (sync) | `GET /groups/{id}/members?$select=<mode fields>&$top=999`, following `@odata.nextLink` | No `$filter`, `$search`, `$orderby`, `$count`, or type casts |
| Lookup by name (admins) | `GET /groups?$search="displayName:<text>"&$select=id,displayName,groupTypes,securityEnabled,mailEnabled,visibility&$top=25&$count=true`, with `ConsistencyLevel: eventual` | Lookup only |
| Lookup member count | `GET /groups/{id}/members/$count`, with `ConsistencyLevel: eventual` | Lookup only; can lag. Counts every direct member object, including nested groups. |
| Lookup owners | `GET /groups/{id}/owners?$select=id,displayName,mail,userPrincipalName&$top=10` | Lookup only |
| Lookup sample | `GET /groups/{id}/members?$select=<mode fields>&$top=10` | Lookup only |

- **Eventual consistency:** only the lookup calls MAY send `ConsistencyLevel: eventual`. The sync MUST NOT.
- **Forbidden calls:** the directory module MUST NOT call `transitiveMembers`, `transitiveMemberOf`, `memberOf`, `checkMemberGroups`, `getMemberGroups`, `checkMemberObjects`, or `getMemberObjects`, and nothing in this feature reads token group claims. A static test enforces this.

### Directory read modes

| | Least privilege (`least_privilege`) | Filtering (`filtering`) |
|---|---|---|
| Application permissions | `GroupMember.Read.All`, `User.ReadBasic.All` | `GroupMember.Read.All`, `User.Read.All` |
| Member fields requested | `id,displayName,mail,userPrincipalName` | Those, plus `accountEnabled,userType` |
| Disabled accounts | Synced. They can't sign in anyway. | Skipped |
| Guests | Synced | Synced only when the synced group allows guests |
| Synced group guest setting | Hidden and ignored | Shown and applied |
| Good fit | Tenants that require least privilege | Tenants that want clean lists and guest control |

- **One mode:** exactly one mode is active, set by `group_membership_sync_directory_read_mode`. The default is `least_privilege`.
- **Group permission:** both modes need `GroupMember.Read.All`, because the admin lookup tool reads owners and group properties. Listing members alone would only need `GroupMember.ReadBasic.All`.
- **Consent:** every permission in both modes needs admin consent.
- **Hidden membership:** groups with hidden membership would also need `Member.Read.Hidden`, so they're refused instead.
- **Switching modes** takes effect at each group's next run. Removals caused by switching to filtering go through the review check like any others.
- **Connection test** (Control Center):
  - Acquires a token, reads a test group the admin names, and reads up to five of its members with the mode's fields.
  - In both modes, it fails with `directory_permission_missing` unless every returned user has non-null `displayName` and `userPrincipalName`. In filtering mode, every user also needs non-null `accountEnabled` and `userType`.
  - The result is stored in settings and shown in Control Center: time, mode, pass or fail, and error code.

### Credential

- **Which credential:** a global shared credential (scope `global` in `functions_workspace_identities.py`), selected in `group_membership_sync_identity_id`.
- **Usage context:** a new usage context, `group_membership_sync` *(new)*, MUST be added to `WORKSPACE_IDENTITY_USAGE_CONTEXTS`. Its auth types are `client_secret` and `managed_identity`.
- **Token scope:** the Graph base URL without `/v1.0`, plus `/.default`, derived from `get_graph_base_url()`. This is File Sync's `_graph_app_scope` logic, moved to a shared helper.
- **Client secret:** MSAL `ConfidentialClientApplication`, using `get_graph_authority()` adjusted to the credential's tenant, as File Sync does.
- **Managed identity:** `ManagedIdentityCredential`, or `DefaultAzureCredential` with the identity's client ID, calling `.get_token(scope)`. Phase 0 verified this in both clouds: the token's audience is the cloud's Graph base URL, and app roles assigned to the identity's service principal appear in its tokens.
- **Token cache:** tokens are cached in the process until five minutes before they expire.

### Requests, retries, and errors

- **Requests:** use `requests` with a 30-second timeout and `allow_redirects=False`. They go only to URLs from `get_graph_endpoint()`, or to `@odata.nextLink` values whose host matches the Graph base URL's host.
- **Throttling (429, 503, 504):** wait for `Retry-After`, at most 60 seconds, and retry at most 5 times. After that, fail with `directory_throttled` (429) or `directory_unavailable` (503, 504).
- **401 and 403:** `directory_permission_missing`, with no retry.
- **404 on the group:** `entra_group_not_found`.
- **Other 4xx:** `directory_request_rejected`.
- **Network errors:** `directory_unavailable`.
- **Messages:** admins see the stable message for each code, never Graph's text.

### Allowed groups

- **Allowed:**
  - security groups (`securityEnabled` is true);
  - Microsoft 365 groups (`groupTypes` contains `Unified`);
  - dynamic-membership groups of either type.
- **Refused** with `entra_group_not_allowed`:
  - distribution groups (mail-enabled, not security-enabled, not `Unified`);
  - groups with `visibility == "HiddenMembership"`.

## Approval modes and decisions

- **Choosing modes:** each synced attachment has an `addition_mode` and a `removal_mode`. A workspace Owner or Admin, or an admin, chooses them, within `group_membership_sync_allowed_addition_modes` and `group_membership_sync_allowed_removal_modes`.
- **Defaults:** new attachments default to `group_membership_sync_default_addition_mode` (`approval_required`) and `group_membership_sync_default_removal_mode` (`automatic`).
- **Admin override:** when a synced group has `approval_required: true`, every attachment's `addition_mode` MUST be `approval_required`.
  - Setting the flag updates each attached workspace document, applying the mode-change rule below.
  - Attaching with, or changing to, `automatic` is refused with `approval_mode_not_allowed`.
- **Changing modes:**
  - From `automatic` to `approval_required` additions: the same write sets `additions_approved_through` to now, so current members stay. People waiting to be removed lose access at once, because marks never admit a leaving record.
  - From `automatic` to `approval_required` removals: the same write sets `removals_approved_through` to now, so people who already left stay removed.
  - Changing to `automatic` needs no mark. Explicit declines still apply.
- **Approve all** sets `additions_approved_through` to the current server time with one workspace document write. **Approve all removals** sets `removals_approved_through` the same way.
- **Individual decisions:** approving or declining specific people writes their own-list records for the person's current episode: `addition_joined_at` is the list record's `joined_at`, and `removal_left_at` is its `left_at`. Individual decisions override the marks.
  - Declining an addition keeps the person out for this episode and lists them as declined. Declining isn't an exclusion, so a later approval admits them without a comment.
  - Declining a removal is offered only for people waiting to be removed. It sets `has_kept_members` on the workspace document, then `kept` on the person's own-list record, so the person stays.
- **Waiting lists:**
  - People waiting to join are synced-list records without `left_at` whose addition isn't approved or declined for the current episode.
  - People waiting to be removed are leaving records whose addition is approved for the current episode, and whose removal isn't approved or declined. Only people who had access can wait to be removed.
  - The paged lists apply these rules exactly. The counts on attachment index records and approvals items MAY be computed with count queries and be approximate.
- **Visibility:** pending, declined, and leaving people are visible only to the workspace's Owner and Admins and to admins.
- **Approvals page:** each `synced_group_waiting` item offers **Approve all additions** and **Approve all removals** separately, and links to the workspace section for individual review.

## Exclusions

- **When recorded.** An exclusion is recorded when a workspace Owner or Admin removes someone, or a person leaves, while an attached synced group, a frozen list, or a kept record gives them access.
  - The removal also deletes any stored membership and clears `kept`.
  - The exclusion records the kind (`removed` or `left`), who, when, and why. The reason is required for `removed` and optional for `left`.
- **Never cleared by a sync.** No sync run reads or changes exclusions.
- **Previously removed.** Excluded people who are still in an attached source are listed as "Previously removed".
- **Restoring someone.** Restoring needs a comment, or the request fails with `comment_required`. It clears the exclusion and records an individual addition approval for the current episode on every synced attachment the person is in, so they're a member at once.
- **Every add path checks for an exclusion:**

  | Path | Behavior |
  |---|---|
  | Native add, classic add, Control Center add | Refuse with `previously_removed` unless the request includes `override_note`. With a note, clear the exclusion and add. |
  | Join request approval (native and classic) | The same as adding |
  | CSV import (adds one row at a time) | The row fails with `previously_removed`, and the import reports it as skipped |
  | Agent tool `add_group_member_for_current_user` | Refuses and explains |

## Exits and frozen lists

Inside the request, exits change only the workspace documents and a few small records. Anything that copies or deletes many records runs as a [maintenance job](#maintenance-job-record), and the request returns 202.

### Detaching

A workspace Owner or Admin, or an admin, can detach a group.

- **Preview.** Shows how many people the group admits to the workspace and, for Remove, how many would lose access.
- **Remove.**
  1. Delete the attachment from the workspace document. Access through it ends at once.
  2. Delete its attachment index record, and close its waiting item.
  3. Queue an `attachment_cleanup` job, which deletes that attachment's decisions from own-list records. For a frozen list, the job also deletes the list's records and their index records.
- **Leave in place.**
  1. In the request: create the frozen list's metadata record, labeled "From <group>, left in place on <date>", set the attachment's `pending_exit`, and queue a `detach_leave_in_place` job.
  2. The job copies everyone the access rule admits through that attachment into the frozen list, except excluded people, and writes their index records.
  3. In one workspace document write, it replaces the synced attachment with a frozen attachment.
  4. It finishes with Remove's steps 2 and 3.

  People keep access throughout. Someone who joins or leaves the Entra group while the copy runs may be missed or included.

### Retiring

An admin can retire a synced group, after a preview of the totals across workspaces. The request sets `status` to `retiring`, which stops runs and new attachments at once. It also records `retire_exit` and queues the job.

- **Remove** (`retire_remove`):
  1. Run the detach Remove steps for every attached workspace.
  2. Delete the synced list's records and their index records.
  3. Set `status` to `retired`.
- **Leave in place** (`retire_leave_in_place`):
  1. Set `frozen_in_place: true` on every attachment. Nothing is copied.
  2. Set `status` to `retired_frozen`.

  Afterward, pending people stay pending and can still be approved. Removal decisions are no longer offered: people already removed stay removed, and people waiting to be removed keep access.

### Narrowing availability

When an availability change would remove a workspace that has the group attached, the request MUST include an exit (`remove` or `leave_in_place`) for each such workspace.
- The request stores the new policy in `pending_availability` and starts each exit as a detach.
- The scheduler applies `pending_availability` once none of those attachments remain, so Leave in place never leaves a gap.

### Frozen lists

- A frozen list counts toward the attachment limit.
- Removing a person from a frozen list records an exclusion.
- Removing the whole list is a detach with Remove.

### Workspace deletion

When the workspace document has `membership_sync`, `delete_group` MUST:
1. queue a `workspace_cleanup` job holding a copy of `membership_sync.attachments`;
2. delete the workspace document only if its ETag still matches the copy. On a conflict, re-read the document, update the job's copy, and try again.

The job first confirms with a point read that the workspace document is gone.
- A read that fails for any other reason is retried at a later tick, never treated as gone.
- If the document still exists an hour after the job was queued, the job is deleted without changes.

It then deletes, in this order:
1. its kept members' index records;
2. its frozen lists' records and their index records;
3. its attachment index records;
4. its own-list partition;
5. its waiting items;
6. the job itself.

Each step is idempotent, so an interrupted cleanup finishes at a later tick. Jobs wait while the feature is off; the leftover records grant nothing, because the workspace no longer exists.

## Requests for new groups

- **Request body:**
  - `group_name` is required, at most 256 characters.
  - `entra_group_id` is optional and must be a GUID.
  - `justification` is required, at most 2,000 characters.
- **No discovery:** every valid request gets the same response, `{"status": "submitted", "request_id": "<approval id>"}`, whether or not the group exists. The API MUST NOT call Graph while handling a request.
- **Limits:**
  - One pending request per workspace per normalized group name, otherwise `request_pending`.
  - At most 5 pending requests per workspace, otherwise `request_limit`.
- **Resolution in Control Center:** an admin finds the group with the lookup tools, then approves with an `entra_group_id` and availability. Approving:
  1. creates the synced group, or adds the workspace to an existing group's availability;
  2. attaches the group to the requesting workspace with the default modes;
  3. marks the approval executed.
- **Denial:** denying needs a reason, which the requester sees.

## Governance and availability

- **Setting availability:** admins set it when they create a synced group or approve a request. The requesting workspace is pre-selected.
- **Large groups:** choosing all workspaces for a group with more members than `group_membership_sync_bulk_action_cap` shows a warning with the member count. The choice stays the admin's.
- **Where it's checked:** the server checks availability when workspace admins browse available groups, when a group is attached, and on every access check (step 7).
- **Audit:** availability changes are recorded in the governance change log.

## Member cap and counts

- **The total:** a workspace's total is its stored members, plus its kept members, plus each attached list's `member_count`. Someone in two sources counts twice.
- **Enforcement:** attaching MUST fail with `member_cap_exceeded` when the total plus the group's `member_count` would exceed `group_membership_sync_max_workspace_members`. Adding someone by hand fails the same way.
- **Growth past the cap:** when a run pushes a workspace past the cap, its Owner and Admins and the Control Center admins are notified, once a day until the workspace is back under. Nobody is removed.

### Features that list every member

Some existing features act on, or list, every member of a workspace:
- group notifications sent to all members, in `functions_simplechat_operations.py` and `functions_collaboration.py`;
- inviting all members to a meeting, in the Microsoft Graph agent action;
- member lists used by agents, workflows, workflow results delivery, and collaboration participants;
- the group workflow user picker.

They MUST get members through the membership module:
- **Up to the cap:** when the workspace's total is at most `group_membership_sync_bulk_action_cap`, they include everyone the access rule admits: stored members, kept members, and approved members of attached groups and frozen lists.
- **Above the cap:** they include stored members only and log that members from Entra groups were left out. API responses that return such a list add `entra_members_omitted: true`, and agent actions say so in their result.
- **One person at a time:** checks about one person, such as whether someone may join a conversation, always use the access rule, whatever the workspace's size.
- **Statistics** keep counting stored members in this release.
- **Conversation list caches:** when a group conversation changes, the list of people whose conversation-list cache is cleared (`functions_conversation_cache.py`) comes from the same member list. Above the cap, people from Entra groups see the change when their cache expires (120 seconds by default).
- **Audience fingerprints:** Microsoft 365 approvals record a fingerprint of who can read a conversation (`workflow_destination_access` and the history `audience` resolver in `functions_m365_runtime.py`). The fingerprint MUST change whenever the effective audience changes, including when people are admitted or removed through Entra groups, so an approval given for one audience doesn't carry over to another. It SHOULD NOT change when the audience doesn't, so routine sync runs don't invalidate approvals. What it includes is decision 16.

## Settings

All keys are new.
- **Defaults** live in `functions_settings.py`.
- **Normalization** lives in a new `get_group_membership_sync_config(settings)` helper.

| Key | Type | Default | Rules |
|---|---|---|---|
| `enable_group_membership_sync` | bool | `false` | The feature switch |
| `group_membership_sync_identity_id` | string | `""` | A global credential with usage `group_membership_sync`. Required before the feature can be saved as on. |
| `group_membership_sync_directory_read_mode` | enum | `least_privilege` | `least_privilege` or `filtering` |
| `group_membership_sync_min_interval_minutes` | int | 15 | 15 to 1,440 |
| `group_membership_sync_default_interval_minutes` | int | 60 | From the minimum to 1,440 |
| `group_membership_sync_allowed_addition_modes` | enum | `both` | `both`, `automatic`, or `approval_required` |
| `group_membership_sync_default_addition_mode` | enum | `approval_required` | Must be an allowed mode |
| `group_membership_sync_allowed_removal_modes` | enum | `both` | `both`, `automatic`, or `approval_required` |
| `group_membership_sync_default_removal_mode` | enum | `automatic` | Must be an allowed mode |
| `group_membership_sync_removal_review_percent` | int | 25 | 1 to 100 |
| `group_membership_sync_removal_review_min_count` | int | 10 | 1 to 50,000 |
| `group_membership_sync_request_expiry_days` | int | 14 | 1 to 90 |
| `group_membership_sync_max_attached_groups` | int | 5 | 1 to 5 |
| `group_membership_sync_max_workspace_members` | int | 50,000 | 1 to 50,000 |
| `group_membership_sync_bulk_action_cap` | int | 500 | 1 to 5,000 |
| `group_membership_sync_cache_seconds` | int | 60 | 0 to 300 |
| `group_membership_sync_stale_alert_hours` | int | 24 | 1 to 168 |
| `group_membership_sync_run_history_days` | int | 90 | 7 to 365 |
| `group_membership_sync_connection_test` | object | `{}` | Written only by the connection test |

- **Admin Settings section:** the settings appear in a new section, `group-membership-sync-section`, next to `group-workspaces-section`. Fields are registered in `admin_settings_fields.py` and navigation in `admin_settings_nav.py`.
- **Feature flag:** `enable_group_membership_sync` reaches the Modern UI through the bootstrap feature flags, which copy `enable_*` keys.
- **What non-admins see:** they need nothing else. `group_membership_sync_identity_id` and `group_membership_sync_connection_test` MUST NOT reach them, so `sanitize_settings_for_user` must strip both keys.

## APIs

### Conventions

- **Request bodies** are parsed strictly, following the `read_strict_json_object` pattern in `functions_group_directory.py`. Unknown fields are rejected with `invalid_request`.
- **Caching:** responses are sent with `Cache-Control: no-store`.
- **Errors** look like `{"error": "<stable message>", "error_code": "<code>"}`, with a matching status code. They never contain exception text.
- **Route registration:** routes use the Swagger decorators their neighbors use. Every route MUST be added to `functional_tests/route_tests/test_route_blueprint_policy_inventory.py` and pinned by a transport test, like `functional_tests/test_group_membership_transport.py`.
- **Feature switch off:** the existing `enabled_required` decorator decides the response.

### Error codes

| Code | Status | Meaning |
|---|---|---|
| `invalid_request` | 400 | The body or query failed validation |
| `not_found` | 404 | The workspace, synced group, attachment, or person wasn't found or isn't visible to the caller |
| `forbidden` | 403 | The caller lacks the required role |
| `not_available` | 403 | The synced group isn't available to this workspace |
| `attachment_limit` | 409 | The attachment limit is reached |
| `already_attached` | 409 | The synced group is already attached to the workspace |
| `member_cap_exceeded` | 409 | The change would exceed the member cap |
| `workspace_status_blocks_add` | 409 | The workspace's status doesn't allow new members |
| `approval_mode_not_allowed` | 400 | Settings or the synced group don't allow the mode |
| `previously_removed` | 409 | The person has an exclusion; include `override_note` |
| `comment_required` | 400 | A restore or override was sent without a comment |
| `request_pending` | 409 | The same group was already requested |
| `request_limit` | 409 | Too many pending requests |
| `entra_group_not_allowed` | 400 | A disallowed group type, or hidden membership |
| `entra_group_not_found` | 404 | Graph returned 404 (admin lookups only) |
| `entra_group_already_synced` | 409 | Another synced group that isn't retired already uses this Entra group |
| `directory_permission_missing` | 502 | The credential lacks a permission |
| `directory_unavailable`, `directory_throttled`, `directory_request_rejected` | 503, 503, 502 | Graph failed, was throttled, or rejected the request |
| `review_hold_active` | 409 | A review hold blocks the action |
| `group_write_conflict` | 409 | The existing conflict code for workspace document writes |

### Control Center APIs

Every route uses `control_center_required('admin')`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v2/control-center/synced-groups` | List synced groups, with filters and paging |
| POST | `/api/v2/control-center/synced-groups` | Create from an Entra group ID, with availability, interval, `approval_required`, and `allow_guests` |
| GET | `/api/v2/control-center/synced-groups/<synced_group_id>` | Details, including attachments and the hold |
| PATCH | `/api/v2/control-center/synced-groups/<synced_group_id>` | Interval, pause or resume, `approval_required`, `allow_guests` |
| PUT | `/api/v2/control-center/synced-groups/<synced_group_id>/availability` | Set availability, with exits for affected workspaces |
| POST | `/api/v2/control-center/synced-groups/<synced_group_id>/sync` | Sync now (202) |
| POST | `/api/v2/control-center/synced-groups/<synced_group_id>/review-hold` | `{"action": "apply", "run_id"}` (202) or `{"action": "discard"}` |
| GET | `/api/v2/control-center/synced-groups/<synced_group_id>/runs` | Run history, paged |
| GET | `/api/v2/control-center/synced-groups/<synced_group_id>/members` | Synced list members, paged and searchable |
| GET | `/api/v2/control-center/synced-groups/<synced_group_id>/retire-preview` | Totals per exit |
| POST | `/api/v2/control-center/synced-groups/<synced_group_id>/retire` | `{"exit": "remove" or "leave_in_place"}`; 202, finished by a maintenance job |
| POST | `/api/v2/control-center/synced-groups/<synced_group_id>/attachments` | Attach to a workspace on its behalf |
| GET | `/api/v2/control-center/entra-groups/search?q=` | Look up Entra groups by name or ID |
| GET | `/api/v2/control-center/entra-groups/<entra_group_id>` | Lookup details: type, member count, owners, nested groups, hidden membership, sample |
| POST | `/api/v2/control-center/synced-groups/connection-test` | `{"entra_group_id"}`; stores the result |
| GET | `/api/v2/control-center/synced-group-requests` | Pending requests |
| POST | `/api/v2/control-center/synced-group-requests/<approval_id>/approve` | Resolve with `entra_group_id` and availability |
| POST | `/api/v2/control-center/synced-group-requests/<approval_id>/deny` | Deny with a reason |

### Workspace APIs

Routes use `login_required`, `user_required`, and `enabled_required("enable_group_membership_sync")`. The caller must be the workspace's Owner or an Admin, or have the Admin or ControlCenterAdmin app role.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/groups/<group_id>/entra-groups` | Attachments, statuses, waiting counts, and allowed modes |
| GET | `/api/groups/<group_id>/entra-groups/available?search=&page=` | Synced groups available to this workspace |
| GET | `/api/groups/<group_id>/entra-groups/attach-preview?synced_group_id=` | Count and cap check |
| POST | `/api/groups/<group_id>/entra-groups/attachments` | Attach with modes |
| PATCH | `/api/groups/<group_id>/entra-groups/attachments/<attachment_id>` | Change modes |
| GET | `/api/groups/<group_id>/entra-groups/attachments/<attachment_id>/detach-preview` | Totals per exit |
| DELETE | `/api/groups/<group_id>/entra-groups/attachments/<attachment_id>?exit=` | Detach with `remove` (200) or `leave_in_place` (202, finished by a maintenance job) |
| GET | `/api/groups/<group_id>/entra-groups/attachments/<attachment_id>/waiting?kind=&search=&page=` | `kind` is `additions`, `removals`, or `declined` |
| POST | `/api/groups/<group_id>/entra-groups/attachments/<attachment_id>/decisions` | `{"kind": "additions" or "removals", "action": "approve", "decline", or "approve_all", "user_ids": [...]}` |
| GET | `/api/groups/<group_id>/entra-groups/excluded?search=&page=` | Previously removed people |
| POST | `/api/groups/<group_id>/entra-groups/excluded/<user_id>/restore` | `{"comment"}` |
| POST | `/api/groups/<group_id>/entra-groups/requests` | Request a new group |

### Member source APIs

Any workspace member can call these, including people who are members only through an attached group, a frozen list, or a kept record. They use `login_required`, `user_required`, and `enabled_required("enable_group_workspaces")`.

Today's member list routes, `GET /api/groups/<group_id>/membership/members` and the classic `GET /api/groups/<group_id>/members`, keep checking stored roles (decided December 10). They refuse people who are members only through an attached group, a frozen list, or a kept record; those people use these APIs, and the Modern UI's member list uses them for everyone.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/groups/<group_id>/membership/sources` | The workspace's own members, then each attached group or frozen list, each with a label and count |
| GET | `/api/groups/<group_id>/membership/sources/<source_id>/members?search=&page=&page_size=` | Approved members of one source, paged. `source_id` is `own` or an attachment ID. Rows are `{userId, displayName, email, role, label}`. |

- **Counts:** the own source counts stored and kept members, and a frozen list counts its `member_count`. An attached group counts its list's `member_count` minus the attachment's waiting additions, so the number can include declined and excluded people.

### Authorization matrix

| Action | Who |
|---|---|
| Manage synced groups, availability, lookups, the connection test, holds, and retirement | Admin or ControlCenterAdmin with Control Center admin access |
| Approve or deny requests for new groups | Admin or ControlCenterAdmin, never the requester |
| Attach, detach, change modes, decide, restore, or request, in a workspace | The workspace's Owner or Admins; Admin or ControlCenterAdmin |
| See pending, declined, leaving, and previously removed people | The workspace's Owner or Admins; Admin or ControlCenterAdmin |
| See member sources and approved members | Any member of the workspace |
| Remove a member, or leave | Today's rules. Records an exclusion when the person has synced, frozen, or kept access. |

## Modern UI

### Control Center: Synced groups

Visible when the feature is on and the bootstrap's `control_center.can_manage_synced_groups` *(new)* is true. `get_control_center_capabilities` sets it under the same condition as `can_manage_groups`.

- **List:** name, type, status, members, attached workspaces, last run, and waiting totals. Filters by status and search.
- **Details drawer:**
  - status and the last run's error;
  - the review hold, with Apply and Discard;
  - availability editor, with a warning when all workspaces is chosen for a group larger than the bulk-action cap;
  - interval, approval override, and guest setting (filtering mode only);
  - attached workspaces with waiting counts, and people waiting in any workspace with approve and decline actions;
  - run history and members, paged.
- **Create:** search Entra groups, review lookup details, then set availability and options.
- **Request queue:** each request with its justification. Approve opens the lookup with the requested name and ID pre-filled.
- **Retire:** a dialog with an exit choice and totals.
- **Connection status:** the last connection test, with a Run test action.

### Workspace: Entra groups section

Visible to the workspace's Owner and Admins when the feature is on. The group workspace context (`functions_workspace_context.py`) reports it as a new manage section, `entra_groups` *(new)*, next to `members`.

- **Attached groups:** each with its status, approval modes, waiting counts, and Detach.
- **Attach:** search groups available to this workspace, preview the count against the cap, choose modes, then **Approve all** right after attaching when additions need approval.
- **Waiting review:** tabs for joining, leaving, and declined. Each is paged and searchable, with per-person approve or decline and **Approve all**.
- **Previously removed:** each person with their removal record, and Restore, which needs a comment.
- **Request a group:** group name, optional ID, and justification. It always confirms "Request sent".

### Members, per source

- **Sections:** the workspace's own members first, then one section per attached group or frozen list, labeled "From <group>". Kept members appear in the own section with their label. Each section is paged and searchable.
- **Hidden people:** pending, declined, and previously removed people never appear here.
- **Add member:** when the response is `previously_removed`, the dialog shows the earlier removal and asks for a note.
- **CSV import:** the import summary lists rows skipped as previously removed.

### Approvals page

- **New types:** `synced_group_request` and `synced_group_waiting`, with labels.
- **Waiting items** offer **Approve all additions**, **Approve all removals**, and a link to the workspace section.
- **Request items** link to the Control Center request queue.

### Interface rules

- **Feature switch:** all new UI is hidden while `features.enable_group_membership_sync` is false.
- **Loading:** every action shows a loading state and stays disabled while it's running.
- **Text and links:** untrusted values render as React text. Links are built from encoded IDs, following `.github/instructions/xss-prevention.instructions.md`.

## Classic interface

- **Notice:** `build_group_details_payload` adds `membership_sync_summary: {"attached_sources": <n>}`. When `n > 0`, `manage_group.js` shows a notice on the Members tab: "This group also has members from Entra groups. Use the Modern interface to see and manage them." The notice is built with `textContent`.
- **Existing actions:** classic add, remove, role change, join approval, and CSV upload keep working, through the server rules above (exclusions and the cap). Nothing else changes in the classic interface.

## Security and privacy

- **Least privilege:** least-privilege mode needs no `User.Read.All`.
- **What's stored:** only ID, display name, email, and join and leave times. `accountEnabled` and `userType` are used during the run and never stored.
- **No discovery:** requests never call Graph and always get the same response. Only admins see lookups.
- **Visibility:** pending, declined, leaving, and previously removed people are visible only to workspace Owners and Admins and to admins.
- **Authorization** is checked on the server for every route, using the membership module. The index never grants access.
- **Responses** return only the fields listed here. Settings for non-admins are sanitized.
- **Graph** is called only from the server, with redirects off and hosts checked.
- **Secrets** stay in the existing credential store (Key Vault). The connection test returns codes, not secrets or raw errors.

## Audit and notifications

### Activity records

Every record carries the workspace's `group_id`, when there is one, so Control Center activity views include it, plus an actor (`system` for runs).

| Activity type *(new)* | When |
|---|---|
| `synced_group_created`, `synced_group_updated`, `synced_group_retired` | Catalog changes; retirement records the exit |
| `synced_group_attached`, `synced_group_detached` | Attach, and detach with its exit |
| `synced_group_run` | Each run, with counts. Per-person changes are in the run's change chunks. |
| `synced_group_hold` | A hold is created, applied, or discarded |
| `synced_group_members_approved`, `synced_group_members_declined` | Approve all or individual decisions, for additions or removals |
| `workspace_member_excluded`, `workspace_member_restored` | Exclusions, and restores with their comments |
| `synced_group_request_created`, `synced_group_request_resolved` | Requests |

### Notifications

- **People waiting:** workspace Owners and Admins get a digest when the number of people waiting goes up.
- **Requests:** requesters and admins are notified through the approval workflow.
- **Admin alerts:** admins are told about review holds, stale syncs (no success within `group_membership_sync_stale_alert_hours`, once per episode), failed connection tests, and workspaces over the cap.
- **"Added to group":** people get this notification only when the action that admits them admits no more people than the bulk-action cap.

## Performance and scale targets

| Measure | Target |
|---|---|
| Access check, uncached | At most 6 point reads (6 RU) and no queries; step 7's reads issued concurrently |
| Access check, workspace with no attachments or kept members | No extra reads |
| Synced group size | 50,000 direct members |
| First sync of 50,000 members | Within 60 minutes at default pacing (validated in Phase 10) |
| Steady-state run with at most 1% change | Within 5 minutes (validated in Phase 10) |
| Approve all | One workspace document write |
| Member list page | At most 100 rows |

## Operations

- **Logging:** log events with the prefix `[GROUP_MEMBERSHIP_SYNC]` through `log_event`, with synced group, workspace, and run IDs. Never log tokens, secrets, or member lists.
- **Health in Control Center:** status, last run, the hold, stale state, and the last connection test.
- **Runbook topics** for the admin docs:
  - applying or discarding a hold;
  - fixing `directory_permission_missing` for each mode;
  - switching modes;
  - retiring a group;
  - finding who had access, and when, from activity records and run change chunks.

## Testing and validation requirements

- **Access rule:** a test for every branch of the order, including read failures and caching. Also:
  - decisions apply only to their episode;
  - an explicit decline wins over automatic mode and the mark;
  - marks never admit a leaving record;
  - frozen in place never re-admits someone already removed.
- **Static tests:**
  - membership arrays are read only in the membership module;
  - the directory module makes no forbidden Graph calls.
- **Sync engine,** with fake directory and store:
  - filtering per mode, including a filtering run that fails on missing properties;
  - holds, including Apply when the removals differ from the held set;
  - idempotency, and a full index repair after a failed run;
  - rejoining starts a new episode, and keeps access only where the person still had it;
  - leaving records approvals that marks had granted, and pending people never gain access by leaving;
  - lock renewal, and stopping when renewal fails;
  - change chunks.
- **Mode changes:** switching to `approval_required` keeps current members and keeps removed people removed.
- **Concurrent writes:** two writers changing the same own-list record don't lose each other's changes.
- **APIs:**
  - authorization for every route (including another workspace's admins);
  - validation;
  - every error code;
  - the request flow's no-discovery behavior;
  - route policy inventory entries and transport tests.
- **Exits:**
  - no gap in access during Leave in place;
  - Leave in place on retirement copies nothing;
  - maintenance jobs resume after an interruption;
  - workspace cleanup never runs while the workspace still exists.
- **Regression:** existing membership, directory, settings, Control Center, and approvals suites pass unchanged.
- **UI:** Playwright tests for each new screen, with fixtures.
- **Scale and end to end:** Phase 10 scale and end-to-end validation in Commercial and Government.

## Documentation obligations

- **Feature doc:** `docs/explanation/features/ENTRA_GROUP_MEMBERSHIP_SYNC.md`, written when the feature ships, with versions, behavior, and tests.
- **Admin docs:** a section in `docs/admin/workspaces.md` covering:
  - every setting;
  - both directory read modes, with their permissions and admin consent;
  - setup for a client secret and for a managed identity;
  - Government cloud notes;
  - the runbook topics above.
- **Workspace admin guide:** attaching groups, approving people, previously removed people, and requests.
- **Docs inventory:** claims for the `enable_*` setting in `docs/_data/features.yml`, and a regenerated `docs/_data/app_surface.yml`.
- **Release notes** for every version that changes code.

## Out of scope and follow-ups

- **Hand-added members:** moving them off the workspace document. Until then they're limited to roughly 5,000 per workspace.
- **Classic interface:** screens for this feature.
- **Graph delta queries** to cut read costs for very large groups.
- **Automatic approval rules** for group requests, such as a naming convention, or groups already assigned to the SimpleChat app in Entra.
- **Granting roles through a group:** any role other than User.
- **Public and personal workspaces.**
- **Large workspaces in member lists:** above the bulk-action cap, features that list every member use stored members only. A search-based picker would remove that limit.
- **Statistics:** counting members from Entra groups in workspace statistics.

## Decisions to confirm in review

1. **Directory read mode default:** `least_privilege`.
2. **Declined additions:** they aren't exclusions, and can be approved later without a comment.
3. **Approvals page:** waiting items offer Approve all additions and Approve all removals as separate actions.
4. **Index repair:** incremental every run, plus a full repair once a day per synced group, plus deletion of stale records found while listing a person's workspaces.
5. **Run history:** kept 90 days, with change chunks of 1,000 people.
6. **Requests:** at most 5 pending per workspace.
7. **Write pacing:** a module constant of 50 per second.
8. **Names:** the API paths, module names, and the capability name `can_manage_synced_groups`.
9. **Settings placement:** next to group workspaces in Admin Settings.
10. **Stale alerts:** after 24 hours without a successful run.
11. **Features that list every member:** above the bulk-action cap, they use stored members only.
12. **Statistics:** count stored members only in this release.
13. **Episodes:** rejoining an Entra group starts a new episode. People who still had access keep it; people who had lost it, or were never approved, wait for approval again.
14. **Background work:** Leave in place, retirement, attachment cleanup, and workspace cleanup run as resumable maintenance jobs, and their requests return 202.
15. **Applying a hold** removes only the people the hold showed. If the group changed further, a new hold replaces it.
16. **Audience fingerprints:** what the Microsoft 365 audience fingerprint includes. Proposed: the stored membership fields, as today, plus `membership_sync.updated_at` and, for each attachment, a list version that the sync engine changes only when it admits, removes, or re-admits someone. A synced group's `last_run` doesn't qualify, because it changes on every run.

## References

- [List group members](https://learn.microsoft.com/en-us/graph/api/group-list-members?view=graph-rest-1.0): direct members only.
- [Get group](https://learn.microsoft.com/en-us/graph/api/group-get?view=graph-rest-1.0)
- [List group owners](https://learn.microsoft.com/en-us/graph/api/group-list-owners?view=graph-rest-1.0)
- [List groups](https://learn.microsoft.com/en-us/graph/api/group-list?view=graph-rest-1.0)
- [Microsoft Graph permissions reference](https://learn.microsoft.com/en-us/graph/permissions-reference)
- [Assign users and groups to an application](https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/assign-user-or-group-access-portal): assignment doesn't cascade to nested groups.
- [Configure group claims](https://learn.microsoft.com/en-us/entra/identity/hybrid/connect/how-to-connect-fed-group-claims): token group claims include nested groups.
- [Entra Connect Sync scheduler](https://learn.microsoft.com/en-us/entra/identity/hybrid/connect/how-to-connect-sync-feature-scheduler)
- [What is Microsoft Entra Cloud Sync?](https://learn.microsoft.com/en-us/entra/identity/hybrid/cloud-sync/what-is-cloud-sync)
