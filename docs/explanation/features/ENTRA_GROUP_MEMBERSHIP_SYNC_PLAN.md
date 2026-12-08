# Proposal: Entra group membership sync for SimpleChat group workspaces

Planning baseline version: **1.0.127** (application)

- **Branch:** `feature/entra-group-membership-sync`, from `origin/Development` at `13dc74cd3`
- **Status:** Draft for review (revision 3)
- **Date:** December 8, 2026
- **Applies to:** Group workspaces only
- **Code references:** pinned to commit [`1d58aa67`][commit] (version 1.0.105), where the design was reviewed. Later changes through `13dc74cd3` don't affect the code it relies on.

## Summary

Today, people join a SimpleChat group workspace only when someone adds them, and every member is stored on the workspace's single Cosmos DB document. This proposal adds **Entra group membership sync** and moves workspace membership off that document, so a workspace can grow to **50,000 members**.

- **One catalog of approved groups.** Each Entra group is approved once, read from Microsoft Graph once per sync, and stored once, however many workspaces use it.
- **Governance at approval.** When admins approve a group, they choose which workspaces may use it. The rule is stored with SimpleChat's existing governance policy model but managed in Control Center.
- **Requests can't be used to discover groups.** Workspace admins can only browse groups already approved for their workspace. To ask for another, they submit its name and, optionally, its ID. Admins look the group up and confirm it in Control Center.
- **Direct members only.** Members of nested groups aren't included. Entra applies the same rule when an app role is assigned to a group, which is how SimpleChat roles are granted today.
- **Sized for 50,000 members.** Membership is stored as small per-person records in member lists outside the workspace document, the way a document's chunks are stored apart from the document record. The document's 2 MB limit no longer caps how many people a workspace can have.
- **What changes.** Workspace membership checks read the member lists. Sign-in and app roles don't change.
- **Clean exits.** Detaching a group from a workspace, or retiring it everywhere, either removes the people it brought in or leaves them in place as regular members.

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
3. Direct members of an attached group are members of the workspace, with the User role. Nested groups are ignored.
4. A workspace can have up to 50,000 members, whether they come from synced groups or are added to the workspace itself.
5. Each synced group's membership is stored once, however many workspaces use it.
6. People added to a workspace itself are never affected by a sync.
7. Detaching or retiring a group can either remove its people or leave them in place.
8. Admins control whether the feature is on, how often groups sync, and the safety limits.
9. It works in Azure Commercial and Azure Government.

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
| **Member lists with per-person records (recommended)** | Also stored apart from the workspace, like chunks, but arranged both by list and by person. An access check reads one small partition, a person's workspaces come from the same read, and each synced group is stored once. Costs a contained change to membership checks and to the places that list or edit members. |

Two earlier ideas, making a workspace's membership come only from Entra and recording a source on every member, are superseded by this design.

## Proposed design

### Terms

| Term | Meaning |
|---|---|
| **Synced group** | An Entra group that admins have approved. SimpleChat reads its direct members on a schedule and stores them once. |
| **Availability** | Which workspaces may use a synced group, set by admins when they approve it. |
| **Attachment** | A link from a workspace to a synced group. The group's direct members become members of the workspace. |
| **Request** | A workspace admin's request to add an Entra group to the catalog. |
| **Member list** | People stored outside the workspace document, one small record each. There's one list per synced group and one per workspace for its own members. |
| **Own member** | Someone who belongs to a workspace itself rather than through a group: added by hand or by CSV import, approved from a join request, or left in place when a group was detached or retired. |
| **Exclusion** | A person a workspace admin removed, or who left the workspace, while still in an attached group. |

### How access is decided

A person is a member of a workspace if either is true:

1. They're one of the workspace's own members. Own members keep their role (Admin, DocumentManager, or User).
2. They're a direct member of a synced group that's attached to the workspace and available to it, and they aren't excluded. They get the User role.

The owner stays on the workspace document. If someone qualifies both ways, their own-member role applies.

- **One partition per person.** SimpleChat also stores each person's memberships together: every list they're on, their role on workspace lists, and their exclusions.
- **One query per request.** A single query returns everything about a person. The result is reused for the rest of the request and cached briefly: 60 seconds is proposed, the same as governance policies ([GOVERNANCE_CACHE_TTL_SECONDS][gov-cache-ttl]).
- **Same failure behavior as today.** If the lookup fails, the request gets no workspace access from the member lists, just as a failed workspace document read denies access today.

### Getting past the document size limit

- **Members move off the workspace document.** Each membership is a small record in a member list, stored twice:
  - by list, for the sync, member lists, and counts;
  - by person, for access checks and for listing a person's workspaces.

  Neither copy grows the workspace document.
- **Cost doesn't grow with workspace size.** Checking access, or listing a person's workspaces, reads only that person's records, whether the workspace has 50 members or 50,000.
- **Shared groups are stored once.** A 50,000-person synced group is about 100,000 small records, however many workspaces attach it. That's far below Cosmos DB's per-partition limit.
- **Two steps.** Phase 1 stores synced groups, and people left in place, in member lists. Phase 3 moves each workspace's existing members off the document into its own member list, and points every membership edit there (see [Moving existing members off the workspace document](#moving-existing-members-off-the-workspace-document)). Until Phase 3, people added by hand stay on the document, and access checks read both places.

### What each sync run does

1. **Read the Entra group.** Call [`GET /groups/{id}/members`][ms-members], which returns direct members only. Read every page (up to 999 entries each), keep users only, and count the nested groups that were ignored.
2. **Compare** the result with the synced group's member list to find who joined and who left.
3. **Check the safety limits** before writing anything. One review covers every workspace that uses the group.
4. **Write the changes.**
   - Add a record for each person who joined, and delete the record of each person who left.
   - Clear the exclusions of people who left, so they're included again if they rejoin later.
   - If the group's removal policy is "add only", people who leave become own members of each attached workspace instead of losing access.
5. **Save** a run record.

Records are written in an order that's safe to repeat, so the next run completes any run that stopped partway. Attaching or detaching a group only changes the workspace's list of attached groups. No members are copied.

### Behavior summary

| Situation | Result |
|---|---|
| Person is a direct member of an attached synced group | Member of the workspace (User) after the next sync |
| Person is only in a nested group inside it | Not a member through the group |
| Person is one of the workspace's own members | Access and role unchanged by any sync |
| An own member is also in an attached group, then leaves the Entra group | Still a member, as an own member |
| Synced person leaves the Entra group | Loses access through the group at the next sync, unless the group is "add only" |
| A workspace admin removes a synced person, or the person leaves the workspace | Excluded; stays out while they remain in the Entra group |
| A workspace admin promotes a synced person, or makes them Owner | Becomes an own member with that role, or the owner, so they keep access if they leave the group |
| Person is in two attached groups | Member while they're in either |
| Group is detached or retired with "leave in place" | Current members become own members, no longer tied to the group |
| Workspace is locked or inactive | Attaching waits until the workspace allows new members; detaching is allowed; attached groups keep following Entra |
| Person was never in an attached group | Never affected |

### Governance: which workspaces may use a synced group

- **Choosing workspaces.** When admins approve a request, or create a synced group themselves, they choose the workspaces that may use it: all workspaces, or a list. The requesting workspace is pre-selected. Admins can change the list later or deny specific workspaces.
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

- **Attaching.** Workspace Owners and Admins attach available synced groups from the workspace's settings, after a preview of how many people the group adds. Attaching follows the existing rule that new members can only be added while a workspace is `active` or `upload_disabled` ([GROUP_MEMBER_ADD_STATUSES][add-statuses]).
- **Detaching** asks what to do with the group's people, with a preview:
  - **Remove** (default): people who were members only through the group lose access.
  - **Leave in place:** the group's current members become own members of the workspace, stored in its member list. They stay as regular members, are no longer labeled as coming from the group, and stop following it.
- **Retiring** a synced group stops new attachments and stops syncing. Admins then choose Remove or Leave in place for every attached workspace at once, with a preview of the totals. Leave in place adds the own members before the group's records are deleted, so nobody loses access in between.

Changes to the workspace document, such as its list of attached groups, go through the existing conditional-write helper ([update_group_document_with_etag_guard][etag-guard]), so they never overwrite a concurrent edit.

### Moving existing members off the workspace document

This is Phase 3, after self-service.

- **What moves.** `users[]`, `admins`, and `documentManagers` move into each workspace's own member list, with their roles. The owner and the workspace's settings stay on the document. Pending join requests are short-lived and stay unless their volume requires moving them too.
- **How.**
  1. Copy each workspace's members into its member list. The copy can be repeated safely.
  2. Check that every workspace's members and roles match between the document and the list.
  3. Switch access checks and member lists to the member list.
  4. For one release, write membership edits to both places and keep the document as a fallback: adding, CSV import, approving join requests, removing, leaving, role changes, and ownership transfer.
  5. After that release, stop writing to the document and remove its member arrays.
- **Rollback.** Until step 5, the document holds the same members as the list, so reads can switch back without losing anything.

### Data model

| Store | Partition key | Contents |
|---|---|---|
| `synced_groups` | `/id` | One record per synced group: Entra group ID and name, interval, removal policy, guest setting, status, attached workspaces, and last run summary |
| `member_lists` | `/list_id` | One record per person per list: each synced group's members, and each workspace's own members with their roles |
| `memberships_by_user` | `/user_id` | The same memberships arranged by person, plus exclusions; read by access checks and to list a person's workspaces |
| `synced_group_runs` | `/synced_group_id` | Run history: people added, removed, and skipped, nested groups ignored, and any error code |
| Workspace document (existing) | — | Keeps the owner and settings, and gains the list of attached synced groups. Its member arrays move out in Phase 3. |
| Governance item policies (existing) | — | Availability of each synced group |
| Approvals (existing) | — | Requests for new groups |

- **Names** are placeholders.
- **Two arrangements.** `member_lists` and `memberships_by_user` hold the same facts arranged two ways, a common Cosmos DB pattern: by list for the sync, member lists, and counts, and by person for fast access checks.
- **Finding workspaces.** Each synced group's record lists its attached workspaces, so finding a person's workspaces takes direct reads rather than a scan.

### Reuse of File Sync patterns

| File Sync today | Membership sync |
|---|---|
| `enable_file_sync`, an admin-only option, and an allowed-workspaces list ([is_file_sync_enabled_for_group][fs-enabled]) | `enable_group_membership_sync`, a catalog managed in Control Center, and availability as a governance policy |
| Sources container | Synced groups |
| Items container recording what each source synced | Member lists |
| `remote_delete_policy`: `ignore` or `hard_delete`, affecting only what the source created ([_handle_remote_deletes][fs-deletes]) | Removal policy: "remove people who leave" or "add only", affecting only access that came from the group |
| Runs container | Run history |
| 15-minute minimum interval ([settings][fs-settings]) | Minimum and default intervals |
| Shared credentials with client secret or managed identity ([functions_workspace_identities.py][identities]) | A shared credential with Microsoft Graph application permissions |
| Scheduled job on one server at a time ([run_file_sync_scheduler_loop][fs-loop], [acquire_distributed_task_lock][task-lock]) | Its own scheduled job and lock |

### Proposed settings

Names follow File Sync's conventions and are placeholders.

| Setting | Proposed default | Purpose |
|---|---|---|
| `enable_group_membership_sync` | Off | Turns the feature on. Turning it off pauses syncing and keeps current membership. |
| `group_membership_sync_min_interval_minutes` | 15 | Shortest interval admins can choose |
| `group_membership_sync_default_interval_minutes` | 60 | Interval for new synced groups |
| `group_membership_sync_default_removal_policy` | Remove people who leave | The alternative is "add only" |
| `group_membership_sync_removal_review_percent` | 25 | A run that would remove a larger share of a group's members waits for admin review |
| `group_membership_sync_request_expiry_days` | 14 | How long a request waits before it's denied automatically |
| `group_membership_sync_max_attached_groups` | 5 | Synced groups one workspace can attach |
| `group_membership_sync_bulk_action_cap` | 500 | Largest number of synced members included by features that act on every member |
| `group_membership_sync_cache_seconds` | 60 | How long a person's memberships are cached |

### Credentials and permissions

- **Credential.** Add a membership sync usage type to the shared credential framework, supporting managed identity (preferred, especially in Azure Government) and client secret. The app-only Graph helper File Sync uses today supports client secret only ([_get_graph_app_token][graph-token]).
- **Graph application permissions** ([reference][ms-permissions]), both requiring admin consent:
  - `GroupMember.ReadBasic.All` (the least privileged option) or `GroupMember.Read.All`.
  - `User.ReadBasic.All`, for names and email addresses. Without it, Graph returns only each member's ID and type.
- **Hidden-membership groups** need `Member.Read.Hidden`, so they're refused instead.
- **Clouds.** Graph requests already use the configured cloud, including Azure Government and custom endpoints ([get_graph_base_url][graph-base]).
- **What the sync never uses:**
  - transitive APIs (`transitiveMembers`, `transitiveMemberOf`, `checkMemberGroups`, `getMemberGroups`);
  - token group claims;
  - `$filter`, `$search`, `$orderby`, or type-cast queries on the member list. These need `ConsistencyLevel: eventual` and read an index that can lag behind recent changes.

### Timing

- **Interval.** Admins set each synced group's interval, no shorter than the minimum. Control Center also has a **Sync now** action.
- **On-premises AD.** On-premises AD groups have to reach Entra first. Entra Connect Sync runs [every 30 minutes by default][ms-connect]; Cloud Sync runs [about every two minutes][ms-cloud-sync].
- **Worst-case delay.** Roughly the AD sync interval, plus the SimpleChat interval, plus the cache time. Groups created in the cloud skip the AD step.
- **Comparison.** App roles only refresh when the user signs in again.

### Scale and performance

- **Graph reads.** A 50,000-member group is about 50 pages per sync.
- **Cosmos DB writes.**
  - The first sync of a large group writes about two small records per person. A "leave in place" exit, or the Phase 3 move, writes about two per person per workspace.
  - These writes are paced so they don't starve the app's Cosmos DB throughput.
  - Later syncs write only changes.
- **Access checks.** One single-partition query per request, cached as described above.
- **Member lists and counts.** Member lists page through members instead of loading tens of thousands of names at once. Counts come from each list rather than from loading members.
- **CSV import** keeps its 1,000-row batches. After Phase 3, the only limit on adding more is the 50,000-member target.
- **Features that act on every member** include synced members only up to the bulk-action cap. Above it, they cover own members and managers, and say so:
  - group-wide notifications ([_get_group_notification_recipient_ids][notify-recipients]);
  - inviting all group members to a meeting from the Microsoft Graph plugin ([msgraph_plugin.py][msgraph-invite]).
- **Member pickers** that list every member switch to search: collaboration participants ([functions_collaboration.py][collab-members]) and workflow user selection ([route_backend_workflows.py][workflow-members]).
- **Later optimization.** Graph delta queries can cut read costs for very large groups.

### Safety controls

- **Incomplete reads.** A run changes nothing unless it read every page of the Entra group. Authorization errors (401, 403) and throttling are failures, never an empty group. The sync waits as long as Graph's `Retry-After` header asks, and backs off after repeated failures.
- **Large removals.** A run that would remove more than the review percentage waits for admin review. A missing group (404) means the group was deleted or the data moved to another tenant. That counts as removing everyone, so it waits too. One review covers every attached workspace.
- **Pausing.** Admins can pause any synced group.
- **Concurrency.** One run per synced group at a time.
- **Stale syncs.** Admins are alerted when a group hasn't synced successfully for a set time.
- **Cleanup.** Deleting a workspace deletes its attachments, exclusions, and member list.

### Audit and notifications

- **Audit.** SimpleChat records:
  - requests and approvals;
  - availability changes, in the governance audit log;
  - attachments, detachments, and retirements, with the exit choice made;
  - each run's joiners and leavers.

  Together with the existing records of manual changes ([_log_group_member_addition][log-add]), Control Center can show who had access to a workspace and when.
- **Notifications.**
  - Requesters and admins are notified through the approval workflow.
  - Workspace owners get a summary when a group is attached, detached, or retired.
  - People get the usual "added to group" notification ([_notify_group_member_addition][notify-add]) only for groups within the bulk-action cap.

### User experience

- **Control Center → Synced groups (new):**
  - the catalog, with each group's status, size, availability, and attached workspaces;
  - the request queue and the lookup tool;
  - the availability editor and run history;
  - **Sync now**, **Pause**, and **Retire**.
- **Workspace settings → Entra groups:**
  - attach an available group, after a preview;
  - request a new group with its name, an optional ID, and a justification;
  - see each attached group's status;
  - detach with Remove or Leave in place.
- **Member list.** Synced members show a "From <group>" label. The list is paged and searchable. Own members appear as regular members.

## What changes and what doesn't

**New**

- **Service and APIs.** The sync service and its scheduled job, Control Center APIs and UI, and workspace attach and request APIs and UI. New routes get route policy tests.
- **Containers.** Four new Cosmos DB containers. The deployers ([Bicep][deploy-bicep], [Terraform][deploy-tf], [Azure CLI][deploy-cli]) and data management ([functions_data_management.py][data-mgmt]) each list containers explicitly, so they all need the new ones, including for data export and migration.
- **Governance and approvals.** A governance entity type for synced groups, and an approval request type with its own expiry.
- **Credentials.** A membership sync usage type for shared credentials.
- **Settings and documentation.** The repo's docs coverage tests require documentation for new admin settings.

**Changed**

- **Membership checks.** The membership helpers read the member lists. The roughly 250 places that call them don't change.
- **Lists of a user's workspaces** include workspaces they reach through member lists:
  - [get_user_groups][get-user-groups] and [search_groups][search-groups];
  - the group directory ([functions_group_directory.py][directory-query]);
  - Control Center's user details ([route_backend_control_center.py][cc-user-groups]).

  Anything built on these lists counts that membership too, including governance policies for agents and actions that target workspaces ([get_user_governance_group_ids][gov-user-groups]).
- **Member counts and lists** read from member lists and page through them.
- **Features that act on every member, and member pickers,** change as described under [Scale and performance](#scale-and-performance).
- **Code that edits membership.**
  - Phase 1: removing or leaving adds an exclusion, and promoting a synced person, or transferring ownership to them, makes them an own member.
  - Phase 3: every membership edit writes to the member lists. That covers the classic routes ([route_backend_groups.py][classic-routes]), the newer membership API ([functions_group_membership.py][native-api]), Control Center, CSV import, and the agent tool ([add_group_member_for_current_user][agent-add]).
- **Chat cache.** The chat bootstrap cache is refreshed when membership changes.

**Unchanged**

- Sign-in and app roles.
- The workspace owner and settings, which stay on the workspace document.
- API responses that return selected fields, such as [build_group_details_payload][details-payload]. New fields are added only where they're needed.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| A bug in the new lookup grants or denies access wrongly | Focused tests of every access combination, plus parity checks against the document before Phase 3 switches reads. The feature is off by default |
| Extra cost per request | One single-partition query per request, cached |
| Moving existing members in Phase 3 loses or changes someone's access | A copy that can be repeated, per-workspace parity checks, and a release with writes to both places and the document as a fallback |
| A failed or partial Graph read removes people | Changes apply only after a complete read, and errors never count as an empty group |
| A deleted group, or data moved to another tenant, removes everyone | Treated as a large removal and held for admin review |
| One wrong approval affects many workspaces | Availability per group, the review threshold, and a pause switch per group |
| Requests used to discover groups | Workspace admins only search approved groups, and the request form reveals nothing |
| The sync's credential can read every group's membership in the tenant | Admin consent, managed identity, management only in Control Center, and audit records |
| A group's member names and emails become visible to workspace members | Admins accept this at approval, availability limits which workspaces see them, and hidden-membership groups are refused |
| Features that act on every member reach tens of thousands of people | The bulk-action cap |
| Very large first syncs or moves spike Cosmos DB usage | Paced writes |
| Removals take up to one interval plus the cache time | The interval minimum, Sync now, and a documented delay |

## Rollout

1. **Foundation (admins only).** Member lists and lookups, synced groups, availability policies, attachments made by admins in Control Center, the sync service, and audit. The feature is off by default. Workspaces can reach 50,000 members through synced groups.
2. **Self-service.** Workspace admins attach available groups and request new ones. Adds the request queue and lookup tools, plus member list labels and paging.
3. **Existing members move off the workspace document.** Copy, parity checks, a release with writes to both places, then the switch. This removes the remaining limit on people added to a workspace itself.
4. **Later.** Automatic approval rules (for example, a naming convention, or groups already assigned to the SimpleChat app in Entra) and Graph delta queries.

## Testing

- **Access decisions:** own members only, synced only, both, excluded, left in place, in two groups, promoted, availability narrowed, feature off, and lookup failure.
- **Sync service,** with a fake Graph client:
  - only direct members are added;
  - multi-page reads work, and partial failures change nothing;
  - 401, 403, and 404 responses;
  - the review threshold;
  - a run that stops partway is completed by the next one;
  - "add only".
- **Exits:** detach and retire, each with Remove and with Leave in place. Leave in place must leave no gap in access.
- **Requests:** search returns approved groups only, the request form reveals nothing, requesters can't approve their own requests, and requests expire.
- **Governance:** availability is enforced when browsing, when attaching, and on every access check. System-managed policies can't be edited from the governance page.
- **Scale:**
  - a synced group of 50,000 members: the sync, access checks, member list paging, and leave in place;
  - after Phase 3, a 50,000-member workspace built from CSV imports.
- **Phase 3 move:** per-workspace parity, writes to both places, and switching back.
- **Static test:** no transitive Graph APIs are used.
- **Existing tests:** membership and permission tests keep passing.

## Open decisions

| Decision | Recommendation | Status |
|---|---|---|
| Capacity target | 50,000 members per workspace | Agreed |
| Who manages synced groups | Admins, in Control Center | Agreed |
| Who can request and attach | Workspace Owners and Admins | Agreed |
| Who approves | Admin or ControlCenterAdmin, never the requester | Agreed |
| Availability at approval | Admins choose all workspaces or a list; the requesting workspace is pre-selected | New; replaces "all workspaces by default" |
| Default removal policy | Remove people who leave; "add only" available | Agreed |
| Sync interval | 60 minutes by default, 15 minutes minimum | Agreed |
| Review threshold for removals | 25% of a group's members | Agreed |
| Detaching and retiring | Remove by default; Leave in place available | Agreed |
| Turning the feature off | Pause syncing and keep current membership | Agreed |
| Allowed Entra group types | Security groups and Microsoft 365 groups; no distribution lists or hidden-membership groups | Agreed |
| Disabled accounts and guests | Skip disabled accounts; include guests only when a synced group allows it | Agreed |
| Second-admin approval when admins create a synced group directly | Not in the first version | Agreed |
| Request expiry | 14 days | New; implements the agreed "longer than 3 days" |
| When existing members move off the workspace document | Phase 3, after self-service. Until then, people added by hand are limited to roughly 5,000 per workspace | New |
| Bulk-action cap | 500 | New |
| Membership cache time | 60 seconds | New |
| Locked or inactive workspaces | Attaching waits until the workspace allows new members; detaching is allowed; attached groups keep following Entra | New |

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
