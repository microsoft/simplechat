# Microsoft 365 App Role

## Overview

Microsoft 365 has been on or off for the whole deployment. Each source an administrator turns
on in Admin Settings > Enterprise Connections is open to every signed-in user. **Require
M365User App Role** lets an administrator turn sources on and still choose who uses them, the
same way orchestration, workflows, URL Access and Deep Research can be narrowed to an app role.
A deployment of 10,000 users can roll Microsoft 365 out to 1,000 of them by assigning the role
to a group. Holders of the `M365User` app role get the sources that are on. Everyone else sees
none.

- **Version:** 1.0.294
- **Deployer version:** 1.0.46 (adds the role to `appRegistrationRoles.json`)
- **Dependencies:** Microsoft 365 Enterprise Connections, Entra ID app roles on the SimpleChat
  app registration

## Technical Specifications

### Setting

| Key | Default | Depends on |
| --- | --- | --- |
| `require_member_of_m365_user` | `False` | None. The sources are global actions behind the Enterprise Connections switches, not a settings key. |

It appears in Admin Settings under **Enterprise Connections > Microsoft 365**, in the classic
pane and in the V2 admin field catalog (Access group). It is also in the app role registry, so
the Access & Roles page lists it with the other role requirements.

### Enforcement

- `functions_settings.is_m365_enabled_for_user(settings, user_roles)` answers the role half.
  Role names are compared without regard to case.
- `functions_m365_enterprise.get_m365_source_policy()` gives a signed-in caller without the role
  an empty policy. Everything that reads the policy then sees no sources for that caller:
  - the Microsoft 365 actions loaded into chat and agents (`restrict_m365_functions`)
  - the sources orchestration and the workflow planner offer
  - the action types offered when creating a personal or group action
  - the Profile sources
  - the permissions sign-in asks for
- Every place that refuses a source that is off refuses this caller with
  `M365AccessNotGranted`. It has code `m365_role_required`, the message "Your administrator has
  not given you access to Microsoft 365.", and is a subclass of `M365SourceNotEnabled`.
  Microsoft 365 routes answer it with 403. This covers connecting in Profile, saving sharing
  preferences, saving a personal or group Microsoft 365 action, and saving a workflow that
  reads Microsoft 365.
- Every workflow run a person starts is checked against that person's own roles before
  anything is queued or run: Run now (durable or not, personal or group), resuming failed
  items, durable decisions and resume, a saved workflow started from chat orchestration,
  accepting a workflow hand-off, and the inbound MCP `execute_workflow` tool. The MCP tool
  checks the app roles in the caller's delegated token (its `roles` claim), the same roles it
  already checks for workflows; a token that carries no roles is refused for a workflow that
  uses Microsoft 365 whenever the requirement is on. The check,
  `functions_m365_runtime.require_m365_workflow_admission()`, resolves the workflow's typed
  Microsoft 365 manifest (`workflow_m365_manifests`) only for a person the requirement leaves
  out, and refuses with `m365_role_required` when the workflow uses Microsoft 365 (403 from the
  routes, a "not started" reason in chat, `handoff_m365_role_required` (403) for a hand-off, a
  permission error from the MCP tool). A workflow whose Microsoft 365
  use can't be resolved is refused too. A workflow that doesn't use Microsoft 365 is not
  affected. The check sits at the start because a queued, durable or group run later executes
  without the person who started it.
- `functions_m365_connections.get_m365_access_token()` also checks the role before it issues any
  delegated token in a request, as a second line. Legacy Microsoft Graph operations outside the
  four sources stop there too. The caller's roles are the ones checked, because they are the
  only roles SimpleChat has: the sign-in token carries them, and an owner's roles are not
  stored.
- The workflow runner and pending delivery push a synthetic request for background work, with
  a session user assembled for the run (roles `['User']`). They call
  `mark_m365_request_without_caller()`, so the requirement is not judged from those assembled
  roles; the work runs as it would with no request.
- `GET /api/m365/preferences` returns `access_granted`. Profile (classic and V2) uses it to say
  that the caller has not been given access, instead of saying that no source is turned on.

### What is not gated

- **Run as approvals already given.** Turning the requirement on doesn't revoke them. A
  scheduled workflow, and a pending delivery, runs under the binding or approval its owner gave
  while signed in, with no caller to check, so it keeps the organization's policy. Those
  scheduled runs continue until the binding is revoked. A new binding can't be made without
  the role, because connecting a workflow's sources is refused. A group member without the role
  can't start a group workflow that uses Microsoft 365, but its schedule, which runs under the
  owner's binding, continues.
- **Admin Settings > Enterprise Connections.** The administrator pane reads the organization's
  policy directly, so an administrator without the role still sees and edits every source.
- **Reading history.** Approvals, audit records and conversations that already used
  Microsoft 365 still render.

### Files

- `application/single_app/functions_settings.py`: default, `M365_USER_APP_ROLE`,
  `has_m365_user_app_role`, `is_m365_enabled_for_user`
- `application/single_app/functions_m365_enterprise.py`: `m365_caller_has_access`,
  `M365AccessNotGranted`, the per-caller `get_m365_source_policy`
- `application/single_app/functions_m365_runtime.py`: `require_m365_workflow_admission`
- `application/single_app/route_backend_workflows.py` (`_m365_admission_refusal`),
  `functions_orchestration_workflow_runs.py`, `functions_orchestration_workflow_handoff_decisions.py`,
  `functions_mcp_server_tools.py` and `application/v2_ui/src/lib/workflowHandoffs.ts`: the run
  starts that call it
- `application/single_app/functions_m365_connections.py`: the token gate in
  `get_m365_access_token`, ahead of the workflow branch
- `application/single_app/functions_workflow_runner.py` (`_ensure_execution_context`) and
  `functions_m365_runtime.py` (`delivery_context`): mark their synthetic requests
- `application/single_app/route_backend_m365.py`: 403 for `m365_role_required`, and
  `access_granted` on the preferences read
- `application/single_app/admin_app_roles.py`, `admin_settings_fields.py`,
  `route_frontend_admin_settings.py`, `templates/admin/_panes/enterprise-connections.html`
- `application/single_app/templates/profile.html`, `static/js/profile/profile-m365.js`,
  `application/v2_ui/src/components/settings/M365Cards.tsx`
- `deployers/azurecli/appRegistrationRoles.json`, `deployers/version.txt`

## Usage

1. In the Entra app registration for SimpleChat, make sure the **Microsoft 365 User** role
   (value `M365User`) exists. New deployments get it from `appRegistrationRoles.json`. For an
   existing deployment, add it to the registration's app roles.
2. In the Enterprise App, assign the role to the users or groups who should have Microsoft 365.
   To roll out in waves, assign it to one Entra group and add people to that group.
3. In Admin Settings > Enterprise Connections, turn on the sources you allow, then turn on
   **Require M365User App Role** and save.
4. Assigned users sign in again (roles arrive in the sign-in token) and see the sources in
   Profile.

Assign the role before you turn the requirement on, or nobody can use Microsoft 365. To open it
to everyone again, turn the requirement off; the role assignments can stay.

## Testing and Validation

- `functional_tests/test_m365_user_app_role.py`:
  - the per-user check's truth table
  - the empty policy and the `m365_role_required` refusal for a caller without the role
  - the organization's policy for a holder and for work outside a request
  - the token gate's position in `get_m365_access_token`
  - the run check: a holder is admitted without resolving the manifest; a caller without the
    role is refused for a workflow that uses Microsoft 365 (or whose use can't be resolved),
    and admitted for one that doesn't
  - a group member without the role refused by the route helper with their own roles
  - every run start checks before it queues or runs (durable Run now included); scheduled and
    worker-continued runs don't
  - the 403 and the Profile messages
  - that the setting is registered, saved, shown and defined for the app registration
- `functional_tests/test_admin_app_role_settings_consistency.py`: the admin copy, and the role
  in the app registration manifest.
- `functional_tests/test_orchestration_workflow_run_adapter.py` and
  `test_orchestration_workflow_handoff_routes.py`: a chat-started run and a hand-off accept are
  refused before anything is queued, with the caller's own roles.
- `functional_tests/test_m365_run_admission_entrypoints.py`: the MCP tool refuses a token
  without the role or without roles before queueing or taking the run lock, admits a holder, a
  workflow without Microsoft 365 and everyone while the requirement is off; and the storage
  readers in the MCP tool and hand-off modules run against the installed Cosmos SDK's response
  types, the owner-runtime evidence the Cosmos boundary inventory records for them.

A user whose role changes keeps their current token until they sign in again.
