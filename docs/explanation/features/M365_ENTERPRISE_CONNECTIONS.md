# Microsoft 365 Enterprise Connections

## Overview

Admin Settings has a new **Enterprise Connections** tab. Its first entry is **Microsoft 365**, which has one switch per source: Calendar, Email, OneDrive and SharePoint Online. An administrator turns a source on, picks which of its operations people may use, and sets its sharing and delivery limits. That decision then drives everything else:

- **Profile** offers sharing preferences, chat sign-in and workflow sign-in only for the sources that are on. When no source is on, Profile says Microsoft 365 is not available and offers nothing to connect.
- **Sign-in** asks Microsoft only for the permissions the allowed operations need. When an administrator turns on more operations, Profile asks people who already connected to reconnect for the new permissions.
- **Personal and group Microsoft 365 actions** work only while their source is on, and they can narrow the administrator's operations but never add to them.
- **Workflows** can read Microsoft 365 without an agent. A task that runs on the model names the sources it reads, and the actions behind the switches serve it. This covers workflows proposed from chat ("Weekly Email Priorities") as well as workflows built in the editor.

Before this change, Profile settings had no relationship to whether an administrator had created any Microsoft 365 action, so people could connect sources that nothing could use. Separately, a workflow could reach Microsoft 365 only through an agent that loaded a Microsoft 365 action, so a proposed workflow that read email was shown as "Unavailable: None of your agents can do everything this workflow needs."

**Version:** 0.261.557

**Dependencies:** the typed Microsoft 365 actions (`m365_calendar`, `m365_email`, `m365_onedrive`, `m365_sharepoint`), the legacy `msgraph` action, global actions, the Microsoft 365 connection and execution runtime, and the workflow runner and workflow proposal planner.

## Technical Specifications

### One source of truth

The enabled global Microsoft 365 actions are the only record of what the organization allows. There is no copy in settings that could drift from them. `functions_m365_enterprise.py` reads them into a policy of `{source: allowed operation names}`, cached once per request. The policy unions every enabled typed action and every enabled legacy `msgraph` action, counting each operation under its own source.

Each switch edits one global action of its type, marked `managed_by: "enterprise_connections"`:

- **Turning a source on** enables that action, or creates it from the type's defaults. If none is marked, the oldest existing action of that type is adopted, so agents that reference it keep working.
- **Turning a source off** disables every global action of that type, so the switch means what it says.
- **Other actions:** a legacy `msgraph` action can still allow a source. The pane lists any other global actions that allow a source, so the administrator can disable them on the Actions tab.

Global typed Microsoft 365 actions have one writer: `save_global_action(..., managed=True)`, which only the switches call. The Actions tab no longer offers Microsoft 365 types for global actions, and its add and edit routes refuse them with a message that points to Enterprise Connections.

### Where the bound applies

| Point | What it does |
|-------|--------------|
| `functions_m365_execution._manifest_functions` | Consent and preflight build effective manifests only from allowed operations |
| `semantic_kernel_plugins/msgraph_plugin.py` | A loaded plugin exposes only allowed operations |
| `functions_action_catalog.py` | An action with no allowed operation is not offered to orchestration; descriptor capabilities are filtered |
| `functions_m365_runtime._step_action_manifest` | Orchestration action steps run only allowed operations |
| `functions_personal_actions.py`, `functions_group_actions.py` | Saving an action for a source that is off is refused (`m365_source_not_enabled`) |
| `route_backend_plugins.get_plugin_types` | Workspace editors list only sources that are on, with only allowed capabilities; the global editor lists no Microsoft 365 types |
| `route_backend_m365.py` | Profile reads `available_sources`; connecting or saving preferences for a source that is off is refused |
| `functions_m365_connections.py` | Sign-in scopes follow allowed operations; `missing_permissions` drives the reconnect prompts |

A legacy Microsoft Graph operation that reads no source, such as the signed-in profile or security alerts, is outside the switches and passes.

### Sign-in scopes

Each source has base scopes, which its read operations need. Operations that write add their own scopes (`_FUNCTION_SCOPE_NAMES`): `create_calendar_invite` adds `Calendars.ReadWrite`, `send_mail` adds `Mail.Send` and `Mail.ReadWrite`, `mark_message_as_read` adds `Mail.ReadWrite`, and directory lookups add `User.ReadBasic.All`. A source counts as connected once its base scopes are granted. `missing_permissions` lists, for each connected source, the scopes that newly allowed operations still need. Chat preflight asks only for what the selected manifests' remote operations need.

### Workflows without an agent

A workflow task gains an optional `m365_sources` list (`calendar`, `email`, `onedrive`, `spo`). It is allowed only on a task that runs on the model: runner `model`, or `inherit` in a workflow whose runner is the model.

- **Save** (`functions_personal_workflows._normalize_workflow_tasks`, shared by group workflows): refuses sources on an agent or publication task, and refuses a source that is off.
- **Manifests** (`functions_m365_runtime.workflow_m365_manifests`): adds the switch action for each source a model task names, with every allowed operation. Run as, approvals, preflight and the revision fingerprint then govern it exactly as they govern an agent's actions.
- **Execution** (`functions_workflow_runner`): the task runs on the model kernel that calls functions, and `_load_workflow_task_m365_actions` loads the switch actions through `load_agent_specific_plugins`. Such a task is never replayed automatically after an interruption.
- **Proposals from chat:** the planning context tells the planner which Microsoft 365 kinds the default model can use (`workflow_planning.default_model.action_kinds`). These are the sources that are on and that the user may use under governance. A task that needs those kinds may run on `{"type": "model"}`. When the plan is checked, the server writes the task's `m365_sources` from its `task_actions`, and requires `run_as: "self"`. The proposal card counts these tasks as covered and lists their sources.
- **Editors:** the V2 task editor shows a "Microsoft 365 this task reads" picker on model tasks, fed by `m365_sources` in the editor options. The classic editor sends such workflows to V2, because saving there would drop the sources.

A source that only a legacy `msgraph` action allows has no switch action, so a task cannot use it until an administrator turns the switch on.

### APIs

| Route | Purpose |
|-------|---------|
| `GET /api/admin/enterprise-connections/m365` | Each source: on or off, its operations, sharing limit, delivery options, the action behind it and any other actions that allow it |
| `PUT /api/admin/enterprise-connections/m365/<source>` | `{"enabled": bool, "capabilities"?: {...}, "maximum_sharing_acknowledgement"?: "request"\|"today"\|"always", "delivery"?: {"mode", "delay_seconds"}}` |
| `GET /api/m365/chat-connection`, `GET /api/m365/preferences`, `GET /api/m365/connections` | Now include `available_sources`; connection reads include `missing_permissions` |
| `GET /api/user/workflows/editor-options`, `GET /api/group/workflows/editor-options` | Now include `m365_sources`, the sources a model task may read |

Both admin routes use `@swagger_route(security=get_auth_security())`, `@login_required` and `@admin_required`, and they log through `log_event`.

### File structure

- `application/single_app/functions_m365_enterprise.py`: the policy, the gates, the switches and the workflow task helpers.
- `application/single_app/route_backend_enterprise_connections.py`: the admin routes.
- `application/single_app/templates/admin/_panes/enterprise-connections.html` and `static/js/admin/admin_enterprise_connections.js`: the classic pane. The Microsoft 365 Retrieval card moved here from the Actions tab.
- `application/v2_ui/src/components/admin/M365EnterpriseConnection.tsx`: the V2 pane.
- `application/single_app/templates/profile.html`, `static/js/profile/profile-m365.js` and `application/v2_ui/src/components/settings/M365Cards.tsx`: Profile follows the available sources and shows the reconnect prompts.
- `application/v2_ui/src/components/workflows/WorkflowTaskFields.tsx`: the task source picker.

## Usage

### Turning a source on

1. Open **Admin Settings > Enterprise Connections > Microsoft 365**.
2. Turn on a source. It saves at once and creates or enables the action behind it.
3. Under the switch, choose the operations people may use, the longest sharing approval they may give and, for Calendar and Email, how invitations and mail are delivered. Then select **Save options**.
4. People connect the source from **Profile**. Anyone who connected before you allowed more operations sees a reconnect prompt listing the permissions still needed.

### A workflow that reads email

In chat, ask for something like "every Monday, tell me what to focus on this week from my email." With Email on, the proposal runs its email task on the default model, reads the switch's Email action as you (Run as yourself), and needs no agent. In the workflow editor, set a task to run on the model and tick **Email** under "Microsoft 365 this task reads".

## Testing and Validation

- `functional_tests/test_m365_enterprise_connections.py` covers:
  - the policy union, and how legacy actions count;
  - restriction in execution;
  - the save gate and the one-writer rule;
  - scopes and missing scopes;
  - create, adopt, turn off and turn back on;
  - validation, delivery options and the type lists.
- `functional_tests/test_m365_workflow_task_sources.py` covers:
  - the switch action serving a task;
  - the planner projection, and an unchanged context when nothing is on;
  - a model task that reads email with no agent;
  - the proposal reason and summary;
  - the draft rule and the save rules;
  - the workflow manifests and the model runner loading the action.
- `functional_tests/test_support/m365_enterprise.py` runs every other functional test under an organization that has turned every operation on, so tests written before the switches keep their meaning. A test of the switches marks itself `m365_enterprise_policy`. A test that starts a fresh Python process sets the same policy itself.
- The workflow proposal golden fixtures (`test_orchestration_workflow_{handoff,results,runs}_off_golden`) were recaptured for the planner prompt's new sentence about the default model.
- `functional_tests/cosmos_response_boundaries.json` was refreshed. Only module and import digests changed; no Cosmos call changed.

**Limitations:**

- A source allowed only by a legacy `msgraph` action is on for people, but no switch action serves it, so a workflow task cannot use it until the switch is turned on.
- People who connected before an administrator allowed more operations keep their earlier permissions until they reconnect.
