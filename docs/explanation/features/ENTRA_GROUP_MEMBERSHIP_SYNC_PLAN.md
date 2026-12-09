# Proposal: Entra group membership sync for SimpleChat group workspaces

Planning baseline version: **1.0.127** (application)

- **Branch:** `feature/entra-group-membership-sync`, from `origin/Development` at `13dc74cd3`
- **Status:** Draft for review (revision 5)
- **Date:** December 9, 2026
- **Tracking:** [issue #2156](https://github.com/microsoft/simplechat/issues/2156)
- **Specification:** [ENTRA_GROUP_MEMBERSHIP_SYNC_SPEC.md](./ENTRA_GROUP_MEMBERSHIP_SYNC_SPEC.md). Where it and this proposal differ, the specification wins.
- **Implementation plan:** [ENTRA_GROUP_MEMBERSHIP_SYNC_IMPLEMENTATION_PLAN.md](./ENTRA_GROUP_MEMBERSHIP_SYNC_IMPLEMENTATION_PLAN.md)
- **Revision 5:** admins choose a directory read mode (least privilege or filtering), and the decisions confirmed on December 9 are recorded.
- **Applies to:** Group workspaces only
- **Code references:** pinned to commit [`1d58aa67`][commit] (version 1.0.105), where the design was reviewed. Later changes through `13dc74cd3` don't affect the code it relies on.

## Summary

Today, people join a SimpleChat group workspace only when someone adds them, and every member is stored on the workspace's single Cosmos DB document. This proposal adds **Entra group membership sync** and stores synced members outside that document, so a workspace can reach **50,000 members** through synced groups.

- **One catalog of approved groups.** Each Entra group is approved once, read from Microsoft Graph once per sync, and stored once, however many workspaces use it.
- **Governance at approval.** When admins approve a group, they choose which workspaces may use it. The rule is stored with SimpleChat's existing governance policy model but managed in Control Center.
- **Requests can't be used to discover groups.** Workspace admins can only browse groups already approved for their workspace. To ask for another, they submit its name and, optionally, its ID. Admins look the group up and confirm it in Control Center.
- **Direct members only.** Members of nested groups aren't included. Entra applies the same rule when an app role is assigned to a group, which is how SimpleChat roles are granted today.
- **Workspace admins approve who comes in.** People a sync brings in can wait as pending until a workspace admin approves them, one at a time or all at once. Removals can be held the same way. Admins choose which of these modes workspaces may use.
- **Removed people stay removed.** Someone a workspace admin removed is never brought back by a sync. Bringing them back takes a deliberate step and a comment.
- **Sized for 50,000 members.** Synced members are stored as small per-person records in member lists outside the workspace document, the way a document's chunks are stored apart from the document record. The document's 2 MB limit doesn't cap how many people a synced group brings in. Moving hand-added members off the document is deferred until a deployment needs it.
- **What changes.** Workspace membership checks read the member lists as well as the workspace document. Sign-in and app roles don't change.
- **Clean exits.** Detaching a group from a workspace, or retiring it everywhere, either removes the people it brought in or leaves them in place, still labeled with the group they came from.

**Decision requested:** agreement on the approach and on the recommendations under [Open decisions](#open-decisions).

## Background

### How workspace membership works today

- Each group workspace is a single Cosmos DB document in the `groups` container ([config.py][groups-container]). Its owner, members, roles, and pending join requests are stored on it as `owner`, `users[]`, `admins`, `documentManagers`, and `pendingUsers` ([create_group][create-group]).
- Most permission checks go through a few helpers, such as [get_user_role_in_group][get-role], [is_user_in_group][is-user-in-group], and [assert_group_role][assert-role]. They're referenced about 250 times across 78 files, including by scheduled workflows that run without a signed-in user.
- About 50 places in 11 files read the stored member list directly: to list a user's workspaces ([get_user_groups][get-user-groups]), count members, show member lists, and edit membership.
- Workspace owners and admins, Control Center admins, and an agent tool add people one at a time or by CSV import.
- SimpleChat doesn't read Entra group membership for workspaces today. The `Development` and `main` branches contain no Microsoft Graph membership calls, and there's no upstream issue or pull request proposing this.

### How SimpleChat roles handle groups

SimpleChat roles such as Admin, User, and CreateGroups are Entra app roles. They arrive in the sign-in token's `roles` claim, which SimpleChat stores with the session at sign-in ([route_frontend_authentication.py][session-claims]). When an app role is assigned to a group, Entra grants it only to the group's direct members; [the assignment doesn't cascade to nested groups][ms-assign]. This proposal applies the same rule to workspaces.

### The workspace document size limit

- A Cosmos DB document can't exceed 2 MB, and the workspace logo is stored on the same document at up to 1 MB ([GROUP_LOGO_MAX_STORED_LENGTH][logo-limit]). At about 180 bytes per member, that leaves room for roughly 5,000 members.
- CSV imports add up to 1,000 people at a time ([MEMBER_CSV_MAX_ROWS][csv-max]) and can be repeated, so a workspace can reach that limit without any sync.
- Most workspace requests read the whole document, so large member lists slow every request long before the limit.
- The target is 50,000 members per workspace, which covers the largest SimpleChat deployment today.

## Goals

1. Admins approve which Entra groups SimpleChat may use, and which workspaces may use each one.
2. Workspace admins attach approved groups to their workspaces and request new ones.
3. Direct members of an attached group become members of the workspace, with the User role, once they're approved under the workspace's approval mode. Nested groups are ignored.
4. A workspace can have up to 50,000 members through synced groups. People added to the workspace itself stay limited to roughly 5,000 until they move off the document, which is deferred.
5. Each synced group's membership is stored once, however many workspaces use it.
6. People added to a workspace itself are never affected by a sync.
7. Detaching or retiring a group can either remove its people or leave them in place, labeled with where they came from.
8. Admins control whether the feature is on, how often groups sync, which approval modes workspaces may use, and the safety limits.
9. It works in Azure Commercial and Azure Government.
10. Someone removed from a workspace by hand is never brought back by a sync.

## Non-goals

- Members of nested groups.
- Writing anything to Entra. The sync only reads.
- Granting Admin or DocumentManager through a group. Synced members are Users.
- Personal and public workspaces.
- Real-time updates.
- Changes to sign-in or app roles.

## Options considered

### Who configures syncs

| Option | Assessment |
|---|---|
| Per-workspace syncs, set up by admins | Simple, but admins make every decision for every workspace, and a group used by many workspaces is configured many times. |
| **Shared catalog: admins approve, workspace admins attach (recommended)** | Admins decide once per group which workspaces may use it, and workspace admins decide whether to attach it. Each decision sits with the people who own it. |

### How membership is stored

| Option | Assessment |
|---|---|
| Keep members on the workspace document | Today's design. Limited to roughly 5,000 members, and each synced group would be copied into every workspace that uses it. Can't reach 50,000. |
| Continuation documents: extra member pages per workspace | Removes the size limit the way document chunks do. But an access check has to search all of a workspace's pages, finding a person's workspaces means searching every workspace's pages, and each synced group is copied into every workspace that uses it. |
| Check Microsoft Graph on every request | Adds a Graph call to every request, blocks workspace access whenever Graph is unavailable, and only covers synced members. |
| Read group claims from the sign-in token | Group claims [include nested groups][ms-claims] unless limited to groups assigned to the app, are left out entirely when a user is in more than 200 groups, refresh only at sign-in, and need authentication changes. |
| Entra provisioning (SCIM) | Needs a new inbound API with its own authentication, plus provisioning setup in each tenant. |
| **Member lists with per-person records (recommended)** | Also stored apart from the workspace, like chunks, with one small record per person per list. An access check is a few direct reads of that person's records, a separate index lists a person's workspaces, and each synced group is stored once. Costs a contained change to membership checks and to the places that list or edit members. |

Two earlier ideas, making a workspace's membership come only from Entra and recording a source on every member, are superseded by this design.

## Proposed design

### Terms

| Term | Meaning |
|---|---|
| **Synced group** | An Entra group that admins have approved. SimpleChat reads its direct members on a schedule and stores them once. |
| **Availability** | Which workspaces may use a synced group, set by admins when they approve it. |
| **Attachment** | A link from a workspace to a synced group. The group's direct members become members of the workspace once they're approved. |
| **Approval mode** | Per attachment: whether people the group brings in become members automatically or wait for approval, and the same choice for people who leave the group. |
| **Pending** | Someone an attached group has brought in who hasn't been approved yet. They aren't a member. |
| **Request** | A workspace admin's request to add an Entra group to the catalog. |
| **Member list** | People stored outside the workspace document, one small record each. There's one list per synced group and one per workspace for records that belong to the workspace itself. |
| **Frozen list** | A member list that no longer follows Entra: the people left in place when a group was detached or retired. |
| **Own member** | Someone who belongs to a workspace itself rather than through a group: added by hand or by CSV import, approved from a join request, promoted, or kept when a removal was declined. |
| **Exclusion** | A record that a person was removed from a workspace by hand, or left it, while a group or frozen list would otherwise make them a member. It keeps them out until someone deliberately brings them back. |

### How access is decided

A person is a member of a workspace if any of these is true:

1. They're the owner or one of the workspace's own members. Own members keep their role (Admin, DocumentManager, or User).
2. They're a direct member of a synced group that's attached to the workspace and available to it, they've been approved under the attachment's approval mode, and they aren't excluded. They get the User role.
3. They're on a frozen list attached to the workspace, and they aren't excluded. They get the User role.

The owner stays on the workspace document. If someone qualifies more than one way, their own-member role applies.

- **The member lists are the authority.** An access check reads the workspace document, which names the attached lists. It then reads the person's record directly from the workspace's own list and from each attached list. With at most five attached lists, that's at most six small direct reads.
- **One record per person per workspace.** A person's record in the workspace's own list holds whatever is specific to them there: an individual approval, an exclusion, or their place as a kept member.
- **Cached briefly.** The result is reused for the rest of the request and cached: 60 seconds is proposed, the same as governance policies ([GOVERNANCE_CACHE_TTL_SECONDS][gov-cache-ttl]). Changing membership in SimpleChat clears the cached result on the server that handled the change. Other servers catch up within the cache time.
- **A separate index lists a person's workspaces.** SimpleChat also stores, per person, which lists they're on. The index only finds candidate workspaces. Each candidate is confirmed with the access rule before it's shown, so an error in the index can't grant access. Each sync run checks the index against the group's list and repairs any difference.
- **Same failure behavior as today.** If a read fails, the request gets no workspace access from the member lists, just as a failed workspace document read denies access today.

### Getting past the document size limit

- **Synced members live outside the workspace document.** Each is a small record in the synced group's member list. Nothing about them is written to the workspace document apart from the attachment itself.
- **Cost doesn't grow with workspace size.** An access check reads only that person's records, whether the workspace has 50 members or 50,000.
- **Shared groups are stored once.** A 50,000-person synced group is about 50,000 list records and the same number of index records, however many workspaces attach it. That's far below Cosmos DB's per-partition limit. Approvals don't add a record per person (see [Approving who joins and who leaves](#approving-who-joins-and-who-leaves)).
- **Hand-added members stay on the document for now.** They remain limited to roughly 5,000 per workspace, and access checks read both the document and the member lists. Moving them is deferred (see [Moving existing members off the workspace document](#moving-existing-members-off-the-workspace-document)).
- **A member cap.** A setting caps a workspace's total members; 50,000 is proposed. It's checked when a group is attached and when people are added. If an attached group later grows past it, the workspace owner and admins are alerted.

### What each sync run does

1. **Read the Entra group.** Call [`GET /groups/{id}/members`][ms-members], which returns direct members only. Read every page (up to 999 entries each), keep users only, and count the nested groups that were ignored.
2. **Compare** the result with the synced group's member list to find who joined and who left.
3. **Check the safety limits** before writing anything. One review covers every workspace that uses the group.
4. **Write the changes.**
   - Add a record for each person who joined, stamped with the time they joined. Approval marks are compared with that time.
   - For each person who left, delete their record if no attached workspace holds removals for approval. Otherwise mark the record as left, with the time, and delete it once every such workspace has decided.
   - Leave exclusions alone. A sync never clears one.
   - Update the index of each person's lists, and repair any difference between the index and the list.
5. **Update the counts**: the group's stored member count, and for each attached workspace the number of people waiting to join or to be removed.
6. **Save** a run record.

Records are written in an order that's safe to repeat, so the next run completes any run that stopped partway. Attaching a group changes the workspace's list of attached groups and the group's index of workspaces. No members are copied, except by a detach that leaves people in place.

### Behavior summary

| Situation | Result |
|---|---|
| Person is a direct member of an attached synced group, additions automatic | Member of the workspace (User) after the next sync |
| Person is a direct member of an attached synced group, additions need approval | Pending after the next sync; a member once a workspace admin approves them |
| Person is only in a nested group inside it | Not a member through the group |
| Person is one of the workspace's own members | Access and role unchanged by any sync |
| An own member is also in an attached group, then leaves the Entra group | Still a member, as an own member |
| Synced person leaves the Entra group, removals automatic | Loses access through the group at the next sync |
| Synced person leaves the Entra group, removals need approval | Keeps access until the removal is approved. If it's declined, they become an own member labeled with the group |
| A workspace admin removes a synced person, or the person leaves the workspace | Excluded; stays out even if they leave the Entra group and rejoin it |
| An excluded person is still in an attached group | Listed as "Previously removed"; bringing them back needs a comment |
| Someone tries to add an excluded person by hand | The UI shows the earlier removal and asks for a note; CSV import skips the row and reports it; the agent tool refuses and explains |
| A workspace admin promotes a synced person, or makes them Owner | Becomes an own member with that role, or the owner, so they keep access if they leave the group |
| Person is in two attached groups | Member while they're approved through either |
| Group is detached with "leave in place" | Its approved members are copied once to a frozen list on that workspace, labeled with the group |
| Group is retired with "leave in place" | Its list is frozen where it is and stays attached; nothing is copied |
| Workspace is locked or inactive | Attaching waits until the workspace allows new members; detaching is allowed; attached groups keep following Entra |
| Person was never in an attached group | Never affected |

### Governance: which workspaces may use a synced group

- **Choosing workspaces.** When admins approve a request, or create a synced group themselves, they choose the workspaces that may use it: all workspaces, or a list. The requesting workspace is pre-selected. Admins can change the list later or deny specific workspaces.
- **A warning for "all workspaces".** Choosing all workspaces lets any workspace attach the group, including workspaces created later. Control Center says so, with the group's size, when admins choose it for a large group. The choice stays theirs.
- **Existing policy model.** Availability is stored as a governance item policy ([upsert_item_policy][gov-upsert]) under a new entity type ([DEFAULT_ITEM_POLICY_ENTITY_TYPES][gov-entity-types]), with the workspace as the principal. The format already supports:
  - allowing all workspaces or a list;
  - deny lists that override allows ([policy_allows_principal][gov-allows]);
  - auditing and caching.
- **Managed in Control Center.** The policies are marked system-managed, which the governance code already uses to stop a policy from being edited outside the feature that owns it. Admins edit them in Control Center, not on the governance admin page.
- **Enforced on the server.** Availability is checked when workspace admins browse the catalog, when they attach a group, and on every access check.
- **Narrowing availability.** When admins remove workspaces from a group's availability, they see which attached workspaces are affected and choose Remove or Leave in place for each, as with a detach.

### Requests and approvals

1. **Browsing.** Workspace admins can browse and search only synced groups available to their workspace. Nothing else in the tenant can be searched from a workspace.
2. **Requesting a new group.** Workspace admins submit the group's name, an optional group ID, and a justification. The form never says whether the group exists, so it can't be used to discover groups.
3. **Approval workflow.** Requests use Control Center's existing approval workflow ([create_approval_request][approvals-create]):
   - Admins and ControlCenterAdmins review them ([get_approval_roles_for_request_type][approvals-roles]).
   - Requesters can't approve their own requests ([approve_request][approvals-approve]).
   - Both sides get notifications.
   - Unanswered requests are denied automatically, after 3 days today ([TTL_AUTO_DENY_DAYS][approvals-ttl]); this request type gets a longer expiry.
4. **Admin lookup.** Admins use lookup tools in Control Center to find the group and confirm it's the right one. The tools show its type, direct member count, owners, the nested groups that would be ignored, whether its membership is hidden, and a sample of members. Groups with hidden membership are refused.
5. **Approval outcome.** Approving either creates a new synced group or adds the requesting workspace to an existing group's availability. Either way, the group is attached to the requesting workspace.
6. **Limits.** One pending request per workspace per group name, and a small cap on pending requests per workspace.

### Attaching, detaching, and retiring

- **Attaching.** Workspace Owners and Admins attach available synced groups from the workspace's settings. A preview shows how many people the group adds and the workspace's total against the member cap. They choose the attachment's approval modes. Attaching follows the existing rule that new members can only be added while a workspace is `active` or `upload_disabled` ([GROUP_MEMBER_ADD_STATUSES][add-statuses]).
- **Detaching** asks what to do with the group's people, with a preview:
  - **Remove** (default): people who were members only through the group lose access.
  - **Leave in place:** the group's approved members at that moment are copied once into a frozen list attached to the workspace. They stay members, labeled "From <group>, left in place on <date>", and stop following the group.
- **Retiring** a synced group stops new attachments and stops syncing. Admins then choose Remove or Leave in place for every attached workspace at once, with a preview of the totals. Leave in place freezes the group's list where it is. The list stays attached to each workspace, nothing is copied, and nobody loses access in between. People still pending stay pending.
- **Frozen lists.** A frozen list counts toward a workspace's limit on attached lists. Workspace admins can remove people from it one at a time, which excludes them, or remove the whole list.

The workspace document is the authority for what's attached. Each entry names the list and holds the attachment's approval modes and approval marks. Changes to it go through the existing conditional-write helper ([update_group_document_with_etag_guard][etag-guard]), so they never overwrite a concurrent edit. Each synced group also keeps one small index record per attached workspace, used to find workspaces from a group. Every sync run corrects that index against the workspace documents.

### Approving who joins and who leaves

Each attachment has two approval modes. The workspace's Owner or an Admin chooses them, within what admins allow.

**People the group brings in**

- **Approval required** (proposed default): they're pending. They aren't members, and only the workspace's Owner and Admins and Control Center admins can see them.
- **Automatic:** they become members at the sync that finds them.

**People who leave the Entra group**

- **Automatic** (default): they lose access through the group at the next sync.
- **Approval required:** they keep access until someone approves the removal. Declining keeps that person as an own member, labeled with the group they came from. This replaces the "add only" policy in earlier revisions.

How it works:

- **"Approve all" is one write.** Each attachment stores an "approved through" time. Everyone who joined the group before that time is approved, and anyone who joined after it is pending. Removals have the same kind of mark. Only a decision about one person gets its own record. At first attach, the preview is followed by **Approve all**.
- **Who approves.** The workspace's Owner and Admins, from the workspace's settings or the approvals page. Admins and ControlCenterAdmins can do the same from Control Center.
- **Approvals page.** The approvals page shows one item per workspace per group, such as "12 people waiting to join", not one item per person. Pending people never expire and are never denied automatically.
- **Notifications.** Workspace owners and admins get a digest when people are waiting, not one notification per person.
- **Admin control.** Admins set which modes workspaces may choose and the defaults. They can also require approval for a specific synced group, whatever a workspace chose.
- **Large removals come first.** The admin review of a large removal covers the whole group. A workspace's removal approval then applies to whatever that run removes.

### People removed by hand

- **What's recorded.** When a workspace admin removes someone who's a member through an attached group or a frozen list, or that person leaves the workspace, SimpleChat records an exclusion: who did it, when, why, and whether the person was removed or left.
- **Per workspace.** An exclusion applies to the workspace, not to one group. No attached group brings the person back.
- **Never cleared by a sync.** The exclusion stays if the person leaves the Entra group and rejoins it.
- **"Previously removed".** While an excluded person is in an attached group, they're listed separately from pending people, with the record of their removal. Bringing them back needs a comment, even when additions are automatic.
- **Every way of adding people honors it.**
  - The workspace UI and Control Center show the earlier removal and ask for a note before adding the person.
  - CSV import skips those rows and reports them.
  - The agent tool ([add_group_member_for_current_user][agent-add]) refuses and explains.

### Moving existing members off the workspace document

This is deferred. It's needed only when a deployment has workspaces with more than about 5,000 hand-added members, and no deployment does today. Synced groups don't depend on it.

- **What moves.** `users[]`, `admins`, and `documentManagers` move into each workspace's own member list, with their roles. The owner and the workspace's settings stay on the document. Pending join requests are short-lived and stay unless their volume requires moving them too.
- **How.**
  1. Copy each workspace's members into its member list. The copy can be repeated safely.
  2. Check that the workspace's members and roles match between the document and the list, and mark the workspace as moved.
  3. Switch access checks and member lists to the member list.
  4. Write membership edits to both places and keep the document as a fallback: adding, CSV import, approving join requests, removing, leaving, role changes, and ownership transfer.
  5. Once every workspace is marked as moved, stop writing to the document and remove its member arrays.
- **No fixed release count.** Deployments skip releases when they upgrade, so step 5 depends on the per-workspace marks, not on how many releases have passed.
- **Rollback.** Until step 5, the document holds the same members as the list, so reads can switch back without losing anything.

### Data model

| Store | Partition key | Contents |
|---|---|---|
| `synced_groups` | `/synced_group_id` | One record per synced group: Entra group ID and name, interval, guest setting, whether approval is required, status, stored member count, and last run summary. Plus one small index record per attached workspace |
| `member_lists` | `/list_id` | One record per person per list. Synced group lists and frozen lists hold when each person joined and, while a removal is waiting, when they left. A workspace's own list holds kept members with the group they came from, individual approvals, and exclusions. **The authority for access** |
| `memberships_by_user` | `/user_id` | An index of the lists each person is on; used only to list a person's workspaces |
| `synced_group_runs` | `/synced_group_id` | Run history: people added, removed, and skipped, nested groups ignored, and any error code |
| Workspace document (existing) | — | Keeps the owner, settings, and member arrays. Gains the list of attached lists, each with its approval modes and approval marks |
| Governance item policies (existing) | — | Availability of each synced group |
| Approvals (existing) | — | Requests for new groups, and the per-workspace items for people waiting |

- **Names** are placeholders.
- **One authority and one index.** Access is decided from `member_lists` and the workspace document. `memberships_by_user` and the group's per-workspace records are indexes for finding things. Each sync run repairs them, and a mistake in either can't grant access.
- **Finding workspaces.** A person's workspaces come from the index of their lists, then each list's per-workspace records, then a check of each candidate with the access rule. No scan is needed.

### Reuse of File Sync patterns

| File Sync today | Membership sync |
|---|---|
| `enable_file_sync`, an admin-only option, and an allowed-workspaces list ([is_file_sync_enabled_for_group][fs-enabled]) | `enable_group_membership_sync`, a catalog managed in Control Center, and availability as a governance policy |
| Sources container | Synced groups |
| Items container recording what each source synced | Member lists |
| `remote_delete_policy`: `ignore` or `hard_delete`, affecting only what the source created ([_handle_remote_deletes][fs-deletes]) | Removal mode: automatic or held for approval, affecting only access that came from the group |
| Runs container | Run history |
| 15-minute minimum interval ([settings][fs-settings]) | Minimum and default intervals |
| Shared credentials with client secret or managed identity ([functions_workspace_identities.py][identities]) | A shared credential with Microsoft Graph application permissions |
| Scheduled job on one server at a time ([run_file_sync_scheduler_loop][fs-loop], [acquire_distributed_task_lock][task-lock]) | Its own scheduled job and lock |

### Proposed settings

Names follow File Sync's conventions and are placeholders.

| Setting | Proposed default | Purpose |
|---|---|---|
| `enable_group_membership_sync` | Off | Turns the feature on. Turning it off pauses syncing and keeps current membership. |
| `group_membership_sync_directory_read_mode` | Least privilege | Which Graph user permission the sync uses; see [Credentials and permissions](#credentials-and-permissions) |
| `group_membership_sync_min_interval_minutes` | 15 | Shortest interval admins can choose |
| `group_membership_sync_default_interval_minutes` | 60 | Interval for new synced groups |
| `group_membership_sync_allowed_addition_modes` | Both | Whether workspaces may choose automatic additions, approval, or either |
| `group_membership_sync_default_addition_mode` | Approval required | Addition mode for new attachments |
| `group_membership_sync_allowed_removal_modes` | Both | Whether workspaces may choose automatic removals, approval, or either |
| `group_membership_sync_default_removal_mode` | Automatic | Removal mode for new attachments |
| `group_membership_sync_removal_review_percent` | 25 | A run that would remove a larger share of a group's members waits for admin review |
| `group_membership_sync_removal_review_min_count` | 10 | The review applies only when the run would also remove at least this many people |
| `group_membership_sync_request_expiry_days` | 14 | How long a request waits before it's denied automatically |
| `group_membership_sync_max_attached_groups` | 5 | Synced groups and frozen lists one workspace can attach |
| `group_membership_sync_max_workspace_members` | 50,000 | Most members a workspace can have, counting every source |
| `group_membership_sync_bulk_action_cap` | 500 | Largest number of synced members included by features that act on every member |
| `group_membership_sync_cache_seconds` | 60 | How long a person's memberships are cached |

### Credentials and permissions

- **Credential.** Add a membership sync usage type to the shared credential framework, supporting managed identity (preferred, especially in Azure Government) and client secret. The app-only Graph helper File Sync uses today supports client secret only ([_get_graph_app_token][graph-token]).
- **Graph application permissions** ([reference][ms-permissions]). Admins choose one directory read mode, never both, and every permission needs admin consent:

| Mode | Permissions | Disabled accounts and guests |
|---|---|---|
| Least privilege (default) | `GroupMember.Read.All` and `User.ReadBasic.All` | Synced like any other member; a disabled account can't sign in anyway |
| Filtering | `GroupMember.Read.All` and `User.Read.All` | Disabled accounts are skipped; guests are included only when the synced group allows them |

- **Why these permissions.** `GroupMember.Read.All` reads each group's direct members, plus the owners and group properties the admin lookup tools show. `User.ReadBasic.All` returns names and email addresses only. Filtering needs `User.Read.All`, because only it returns whether an account is enabled and whether it's a guest.
- **Connection test.** Control Center checks that the credential has the permissions the chosen mode needs.
- **Hidden-membership groups** need `Member.Read.Hidden`, so they're refused instead.
- **Clouds.** Graph requests already use the configured cloud, including Azure Government and custom endpoints ([get_graph_base_url][graph-base]).
- **What the sync never uses:**
  - transitive APIs (`transitiveMembers`, `transitiveMemberOf`, `checkMemberGroups`, `getMemberGroups`);
  - token group claims;
  - `$filter`, `$search`, `$orderby`, or type-cast queries on the member list. These need `ConsistencyLevel: eventual` and read an index that can lag behind recent changes.

### Timing

- **Interval.** Admins set each synced group's interval, no shorter than the 15-minute minimum, which keeps the sync clear of Graph throttling. Control Center also has a **Sync now** action for when a change can't wait.
- **On-premises AD.** On-premises AD groups have to reach Entra first. Entra Connect Sync runs [every 30 minutes by default][ms-connect]; Cloud Sync runs [about every two minutes][ms-cloud-sync].
- **Worst-case delay.** Roughly the AD sync interval, plus the SimpleChat interval, plus the cache time. Groups created in the cloud skip the AD step. Where approval is required, add the time until someone approves.
- **Comparison.** App roles only refresh when the user signs in again.

### Scale and performance

- **Graph reads.** A 50,000-member group is about 50 pages per sync.
- **Cosmos DB writes.**
  - The first sync of a large group writes about two small records per person: one in the list and one in the index.
  - "Approve all" is one write, however large the group.
  - Retiring a group with "leave in place" copies nothing. Detaching one workspace with "leave in place" copies the group's approved members once, for that workspace only.
  - These writes are paced so they don't starve the app's Cosmos DB throughput.
  - Later syncs write only changes.
- **Access checks.** At most six direct reads per request, cached as described above.
- **Member lists and counts.**
  - Members are shown per source: the workspace's own members, then one section per attached group or frozen list. Each section pages through its list. There's no single merged list to build.
  - Counts are stored: each group's when it syncs, and each workspace's own when its members change. The workspace total is shown as the sum by source, because people in two sources are counted in each.
- **CSV import** keeps its 1,000-row batches.
- **Features that act on every member** include synced members only up to the bulk-action cap. Above it, they cover own members and managers, and say so:
  - group-wide notifications ([_get_group_notification_recipient_ids][notify-recipients]);
  - inviting all group members to a meeting from the Microsoft Graph plugin ([msgraph_plugin.py][msgraph-invite]).
- **Member pickers** that list every member switch to search: collaboration participants ([functions_collaboration.py][collab-members]) and workflow user selection ([route_backend_workflows.py][workflow-members]).
- **Later optimization.** Graph delta queries can cut read costs for very large groups.

### Safety controls

- **Incomplete reads.** A run changes nothing unless it read every page of the Entra group. Authorization errors (401, 403) and throttling are failures, never an empty group. The sync waits as long as Graph's `Retry-After` header asks, and backs off after repeated failures.
- **Large removals.** A run that would remove more than the review percentage, and at least the minimum count, waits for admin review. The minimum count keeps small groups from waiting on every change. A missing group (404) means the group was deleted or the data moved to another tenant. That counts as removing everyone, so it always waits. One review covers every attached workspace.
- **Pausing.** Admins can pause any synced group.
- **Concurrency.** One run per synced group at a time.
- **Stale syncs.** Admins are alerted when a group hasn't synced successfully for a set time.
- **Cleanup.** Deleting a workspace deletes its attachments, exclusions, approvals, frozen lists, and member list.

### Audit and notifications

- **Audit.** SimpleChat records:
  - requests and approvals;
  - availability changes, in the governance audit log;
  - attachments, detachments, and retirements, with the exit choice made;
  - each run's joiners and leavers;
  - who approved additions and removals, whether one person or everyone waiting;
  - exclusions and the comments given when someone is brought back;
  - the group a person came from, kept when they're left in place or kept after a declined removal.

  Together with the existing records of manual changes ([_log_group_member_addition][log-add]), Control Center can show who had access to a workspace and when.
- **Notifications.**
  - Requesters and admins are notified through the approval workflow.
  - Workspace owners get a summary when a group is attached, detached, or retired.
  - Workspace owners and admins get a digest when people are waiting to join or to be removed.
  - People get the usual "added to group" notification ([_notify_group_member_addition][notify-add]) only for groups within the bulk-action cap, and only once they're approved.

### User experience

- **Control Center → Synced groups (new):**
  - the catalog, with each group's status, size, availability, and attached workspaces;
  - the request queue and the lookup tool;
  - the availability editor and run history;
  - people waiting in any workspace, with the same approve and decline actions workspace admins have;
  - **Sync now**, **Pause**, and **Retire**.
- **Workspace settings → Entra groups:**
  - attach an available group, after a preview, and choose its approval modes;
  - request a new group with its name, an optional ID, and a justification;
  - see each attached group's status and how many people are waiting;
  - approve or decline people waiting to join or to be removed, one at a time or with **Approve all**;
  - see people previously removed, and bring one back with a comment;
  - detach with Remove or Leave in place.
- **Member list.** Members are shown per source: the workspace's own members, then a section for each attached group and frozen list, labeled "From <group>". Each section is paged and searchable. Pending and previously removed people are shown only to the workspace's Owner and Admins.
- **Approvals page.** One item per workspace per group when people are waiting.

## What changes and what doesn't

**New**

- **Service and APIs.** The sync service and its scheduled job, Control Center APIs and UI, and workspace attach, request, and approval APIs and UI. New routes get route policy tests.
- **Containers.** Four new Cosmos DB containers. The deployers ([Bicep][deploy-bicep], [Terraform][deploy-tf], [Azure CLI][deploy-cli]) and data management ([functions_data_management.py][data-mgmt]) each list containers explicitly, so they all need the new ones, including for data export and migration.
- **Governance and approvals.** A governance entity type for synced groups, an approval request type for new groups with its own expiry, and an approval item for people waiting that workspace Owners and Admins can act on and that never expires.
- **Credentials.** A membership sync usage type for shared credentials.
- **Settings and documentation.** The repo's docs coverage tests require documentation for new admin settings.

**Changed**

- **One membership module, first.** Before any storage changes, every place that reads the workspace's member arrays directly goes through the membership module. A static test then forbids reading those arrays anywhere else. Without this, a synced member could chat in a workspace that never appears in their list.
- **Membership checks.** The membership helpers read the member lists as well as the workspace document. The roughly 250 places that call them don't change.
- **Lists of a user's workspaces** include workspaces they reach through member lists:
  - [get_user_groups][get-user-groups] and [search_groups][search-groups];
  - the group directory ([functions_group_directory.py][directory-query]);
  - Control Center's user details ([route_backend_control_center.py][cc-user-groups]).

  Anything built on these lists counts that membership too, including governance policies for agents and actions that target workspaces ([get_user_governance_group_ids][gov-user-groups]).
- **Member counts and lists** read from member lists, per source.
- **Features that act on every member, and member pickers,** change as described under [Scale and performance](#scale-and-performance).
- **Code that edits membership.**
  - Removing or leaving adds an exclusion, and promoting a synced person, or transferring ownership to them, makes them an own member.
  - Every way of adding a person checks for an exclusion first: the classic routes ([route_backend_groups.py][classic-routes]), the newer membership API ([functions_group_membership.py][native-api]), Control Center, CSV import, and the agent tool ([add_group_member_for_current_user][agent-add]).
  - With the deferred move, every membership edit writes to the member lists.
- **Chat cache.** The chat bootstrap cache expires on a timer, so a sync doesn't have to refresh it for every person it touches. A membership change made in SimpleChat refreshes it for the person changed.

**Unchanged**

- Sign-in and app roles.
- The workspace owner and settings, which stay on the workspace document.
- Hand-added members, which stay on the workspace document until the deferred move.
- API responses that return selected fields, such as [build_group_details_payload][details-payload]. New fields are added only where they're needed.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| A bug in the new lookup grants or denies access wrongly | Focused tests of every access combination. Access is decided from one authority, and the indexes can't grant it. The feature is off by default |
| Extra cost per request | At most six direct reads per request, cached |
| A place that reads member arrays directly is missed, so synced members are only half recognized | All readers go through one membership module first, enforced by a static test |
| Whoever manages the Entra group decides who gets into the workspace | Approval of additions, required by default, so a workspace admin sees each new joiner |
| A sync brings back someone removed on purpose | Exclusions are per workspace and never cleared by a sync; bringing someone back needs a comment |
| People wait as pending and nobody approves them | Digests, one approvals-page item per workspace per group, Approve all, and the same actions for admins in Control Center |
| A held removal keeps access for someone who left the Entra group | Automatic removal is the default; held removals are an opt-in and show on the approvals page |
| Moving existing members later loses or changes someone's access | Deferred until needed; then a copy that can be repeated, per-workspace parity checks and marks, and the document as a fallback |
| A failed or partial Graph read removes people | Changes apply only after a complete read, and errors never count as an empty group |
| A deleted group, or data moved to another tenant, removes everyone | Treated as a large removal and held for admin review |
| One wrong approval affects many workspaces | Availability per group, the review threshold, and a pause switch per group |
| Requests used to discover groups | Workspace admins only search approved groups, and the request form reveals nothing |
| The sync's credential can read every group's membership, and every user's basic profile, or full profile in filtering mode | Least-privilege mode by default, admin consent, managed identity, management only in Control Center, and audit records |
| A group's member names and emails become visible to workspace members | Admins accept this at approval, with a warning when they choose all workspaces for a large group. Availability limits which workspaces see them, pending people are shown only to workspace admins, and hidden-membership groups are refused |
| Features that act on every member reach tens of thousands of people | The bulk-action cap |
| Very large first syncs spike Cosmos DB usage | Paced writes |
| Removals take up to one interval plus the cache time | The interval minimum, Sync now, and a documented delay |

## Rollout

1. **Foundation (admins only).**
   - First, route every reader of the member arrays through the membership module, with no storage change.
   - Then member lists and lookups, synced groups, availability policies, attachments made by admins in Control Center, approval modes, exclusions, the sync service, and audit.
   - The feature is off by default. Workspaces can reach 50,000 members through synced groups.
2. **Self-service.** Workspace admins attach available groups, request new ones, and approve people from workspace settings and the approvals page. Adds the request queue and lookup tools, plus the per-source member list.
3. **Later.** Automatic approval rules for group requests (for example, a naming convention, or groups already assigned to the SimpleChat app in Entra) and Graph delta queries.
4. **Deferred until needed.** Existing members move off the workspace document, which removes the limit on people added to a workspace itself.

## Testing

- **Access decisions:** own members only, synced only, both, pending, approved by the mark, approved individually, excluded, left in place, kept after a declined removal, in two groups, promoted, availability narrowed, feature off, and a failed read.
- **Sync service,** with a fake Graph client:
  - only direct members are added;
  - disabled accounts and guests are handled as each directory read mode requires;
  - multi-page reads work, and partial failures change nothing;
  - 401, 403, and 404 responses;
  - the review threshold and its minimum count;
  - a run that stops partway is completed by the next one;
  - a wrong index entry is repaired and never grants access.
- **Approvals:**
  - Approve all writes one mark, and later joiners are pending;
  - held removals keep access until decided, and a declined removal keeps the person with the group's label;
  - a group that requires approval overrides the workspace's choice;
  - pending people aren't members anywhere and are visible only to workspace admins.
- **Exclusions:**
  - an excluded person stays out through a leave and rejoin of the Entra group, and with two attached groups;
  - bringing someone back requires a comment;
  - the UI, CSV import, and the agent tool each handle an excluded person as described.
- **Exits:** detach and retire, each with Remove and with Leave in place. Leave in place must leave no gap in access, and retiring must copy nothing.
- **Requests:** search returns approved groups only, the request form reveals nothing, requesters can't approve their own requests, and requests expire.
- **Governance:** availability is enforced when browsing, when attaching, and on every access check. System-managed policies can't be edited from the governance page.
- **Scale:** a synced group of 50,000 members: the sync, access checks, Approve all, paging a source's members, and both exits.
- **Static tests:** no transitive Graph APIs are used, and the member arrays are read only inside the membership module.
- **Existing tests:** membership and permission tests keep passing.

## Open decisions

| Decision | Recommendation | Status |
|---|---|---|
| Capacity target | 50,000 members per workspace through synced groups, enforced by a member cap | Agreed; cap new in revision 4 |
| Who manages synced groups | Admins, in Control Center | Agreed |
| Who can request and attach | Workspace Owners and Admins | Agreed |
| Who approves group requests | Admin or ControlCenterAdmin, never the requester | Agreed |
| Availability at approval | Admins choose all workspaces or a list; the requesting workspace is pre-selected; a warning when all workspaces is chosen for a large group | Agreed; warning new in revision 4 |
| Graph permissions | Admins choose one directory read mode: least privilege (`GroupMember.Read.All` and `User.ReadBasic.All`, the default) or filtering (`GroupMember.Read.All` and `User.Read.All`) | Agreed December 9; replaces revision 4's single choice |
| Approving additions | Each attachment is automatic or needs approval; admins set which modes are allowed | Agreed in revision 4 |
| Default addition mode | Approval required | Agreed December 9 |
| Approving removals | Each attachment is automatic or needs approval; declining keeps the person as an own member. Replaces "add only" | Agreed in revision 4 |
| Default removal mode | Automatic | Agreed |
| Who approves people | Workspace Owners and Admins; Admins and ControlCenterAdmins from Control Center | Agreed in revision 4 |
| People removed by hand | Excluded per workspace, never cleared by a sync; bringing them back needs a comment | Agreed in revision 4 |
| Authority for access | The member lists and the workspace document; the by-person records are only an index | Agreed in revision 4 |
| Sync interval | 60 minutes by default, 15 minutes minimum, with Sync now | Agreed |
| Review threshold for removals | 25% of a group's members, and at least 10 people | Agreed; minimum count new in revision 4 |
| Detaching and retiring | Remove by default; Leave in place available, keeping the group's label. Retiring freezes the list; detaching copies it once | Agreed; mechanics changed in revision 4 |
| Turning the feature off | Pause syncing and keep current membership | Agreed |
| Allowed Entra group types | Security groups and Microsoft 365 groups; no distribution lists or hidden-membership groups | Agreed |
| Disabled accounts and guests | In filtering mode, skip disabled accounts and include guests only when a synced group allows it. In least-privilege mode, sync them like any other member | Agreed; depends on the directory read mode since revision 5 |
| Second-admin approval when admins create a synced group directly | Not in the first version | Agreed |
| Request expiry | 14 days | Agreed December 9 |
| When existing members move off the workspace document | Deferred until a deployment needs it. Until then, people added by hand are limited to roughly 5,000 per workspace | Agreed December 9 |
| Member list | Shown per source, with stored counts | Agreed in revision 4 |
| Bulk-action cap | 500 | Agreed December 9 |
| Membership cache time | 60 seconds, cleared on the handling server when membership is edited | Agreed |
| Locked or inactive workspaces | Attaching waits until the workspace allows new members; detaching is allowed; attached groups keep following Entra | Agreed December 9 |

## References

### Microsoft documentation

- [List group members][ms-members]: direct members only.
- [checkMemberGroups][ms-checkmembergroups]: transitive, so not used.
- [Assign users and groups to an application][ms-assign]: group assignment doesn't cascade to nested groups.
- [Configure group claims][ms-claims]: token group claims include nested groups.
- [Microsoft Graph permissions reference][ms-permissions]
- [Entra Connect Sync scheduler][ms-connect]
- [What is Microsoft Entra Cloud Sync?][ms-cloud-sync]

### SimpleChat code (commit `1d58aa67`)

- **Membership:** [create_group][create-group], [get_user_role_in_group][get-role], [is_user_in_group][is-user-in-group], [assert_group_role][assert-role], [get_user_groups][get-user-groups], [search_groups][search-groups], [update_group_document_with_etag_guard][etag-guard], [GROUP_MEMBER_ADD_STATUSES][add-statuses], [MEMBER_CSV_MAX_ROWS][csv-max]
- **Governance:** [DEFAULT_ITEM_POLICY_ENTITY_TYPES][gov-entity-types], [upsert_item_policy][gov-upsert], [policy_allows_principal][gov-allows], [get_user_governance_group_ids][gov-user-groups], [GOVERNANCE_CACHE_TTL_SECONDS][gov-cache-ttl]
- **Approvals:** [create_approval_request][approvals-create], [get_approval_roles_for_request_type][approvals-roles], [approve_request][approvals-approve], [TTL_AUTO_DENY_DAYS][approvals-ttl]
- **File Sync patterns:** [settings][fs-settings], [is_file_sync_enabled_for_group][fs-enabled], [_handle_remote_deletes][fs-deletes], [run_file_sync_scheduler_loop][fs-loop], [acquire_distributed_task_lock][task-lock], [shared credentials][identities]
- **Graph:** [get_graph_base_url][graph-base], [_get_graph_app_token][graph-token]
- **Features that list every member:** [_get_group_notification_recipient_ids][notify-recipients], [msgraph_plugin.py][msgraph-invite], [functions_collaboration.py][collab-members], [route_backend_workflows.py][workflow-members]

[commit]: https://github.com/microsoft/simplechat/commit/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e
[groups-container]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/config.py#L882-L886
[create-group]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L34
[search-groups]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L78
[get-user-groups]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L224
[get-role]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L272
[assert-role]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L351
[is-user-in-group]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L393
[etag-guard]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group.py#L566
[session-claims]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/route_frontend_authentication.py#L336
[details-payload]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/route_backend_groups.py#L43
[classic-routes]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/route_backend_groups.py#L715
[cc-user-groups]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/route_backend_control_center.py#L3977-L3986
[directory-query]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group_directory.py#L119-L130
[add-statuses]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group_membership_policy.py#L35
[native-api]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group_membership.py
[logo-limit]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_group_settings.py#L134-L136
[csv-max]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/v2_ui/src/lib/groupMembership.ts#L454
[gov-entity-types]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_governance.py#L39
[gov-cache-ttl]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_governance.py#L153
[gov-upsert]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_governance.py#L677
[gov-user-groups]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_governance.py#L1096
[gov-allows]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_governance.py#L1147
[approvals-ttl]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_approvals.py#L78
[approvals-roles]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_approvals.py#L84
[approvals-create]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_approvals.py#L290
[approvals-approve]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_approvals.py#L541
[fs-enabled]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_file_sync.py#L459
[fs-deletes]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_file_sync.py#L4263
[graph-token]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_file_sync.py#L3013
[fs-settings]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_settings.py#L2180-L2200
[fs-loop]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/background_tasks.py#L842
[task-lock]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/background_tasks.py#L105
[identities]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_workspace_identities.py#L44-L69
[graph-base]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_authentication.py#L1304
[log-add]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_simplechat_operations.py#L4170
[notify-add]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_simplechat_operations.py#L4206
[notify-recipients]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_simplechat_operations.py#L4352
[agent-add]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_simplechat_operations.py#L2208
[collab-members]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_collaboration.py#L240
[workflow-members]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/route_backend_workflows.py#L1451
[msgraph-invite]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/semantic_kernel_plugins/msgraph_plugin.py#L937
[data-mgmt]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/application/single_app/functions_data_management.py
[deploy-bicep]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/deployers/bicep/modules/cosmosDb.bicep
[deploy-tf]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/deployers/terraform/main.tf
[deploy-cli]: https://github.com/microsoft/simplechat/blob/1d58aa67fc6d3443f9af8da4b53bb6c6b69c2c4e/deployers/azurecli/deploy-simplechat.ps1
[ms-members]: https://learn.microsoft.com/en-us/graph/api/group-list-members?view=graph-rest-1.0
[ms-checkmembergroups]: https://learn.microsoft.com/en-us/graph/api/directoryobject-checkmembergroups?view=graph-rest-1.0
[ms-assign]: https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/assign-user-or-group-access-portal
[ms-claims]: https://learn.microsoft.com/en-us/entra/identity/hybrid/connect/how-to-connect-fed-group-claims
[ms-permissions]: https://learn.microsoft.com/en-us/graph/permissions-reference
[ms-connect]: https://learn.microsoft.com/en-us/entra/identity/hybrid/connect/how-to-connect-sync-feature-scheduler
[ms-cloud-sync]: https://learn.microsoft.com/en-us/entra/identity/hybrid/cloud-sync/what-is-cloud-sync
