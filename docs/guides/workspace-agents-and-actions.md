---
layout: page
title: "Build agents and actions in My Workspace"
description: "Find an available agent or configure a reusable assistant and its approved tools in the Modern interface."
section: "Guides"
audience: user
version: "0.261.435"
---

## What this does

Use **My Workspace > Agents** to give an assistant a lasting role, model, knowledge
pool, and approved tools. Use **My Workspace > Actions** to configure those tools
once and reuse them across agents. Both open full-page editors in the Modern interface instead of
the classic popup wizards.

Implemented in version: **0.261.096**, recorded in
`application/single_app/config.py`.

Remote-only MCP integration updated in version: **0.261.122**.

Catalogue discovery was implemented in version: **0.261.305**, recorded in
`application/single_app/config.py`.

The authoring examples focus on personal resources. Catalogue discovery spans
all permitted scopes; editing still depends on each workspace's permissions.

## Find and start an agent

Open **Agents** from the Modern interface navigation rail to browse agents available to your
account, rather than build an agent from scratch. **Popular** combines usage
rankings with administrator promotions; choose **All time** or **Last 30 days**
depending on whether you want established or recently used agents.

The Personal, Group, and Enterprise categories narrow the catalogue. Search
looks across every category, including descriptions, group names, models, and
tags. Multiple tag filters require all selected tags. Clearing search restores
the category you were browsing; **Clear filters** also removes tag selections.

Use **Details** to review the agent's role, model, actions, and instructions when
your administrators permit them to be shown. **Chat** starts a new conversation
with that exact agent. A group agent uses its own group even when another group
is active. If its access was revoked or it was removed after browsing, chat
explains that it is no longer available.

Governance-restricted agents are not listed. A promotion does not grant access,
and this page has no agent-specific request-access workflow. When personal
creation is available, **New agent** in the Personal category opens the native
editor; in Group it leads to the active visible group's Agents section.

## Decide what belongs where

An agent describes a job, such as reviewing a contract against an approved policy.
An action supplies a capability that the job needs, such as searching documents,
querying a database, or calling a specialist agent.

Keep connection and authentication details on the action. Explain when the tool
should be used in the agent's instructions, and narrow the agent's action
capabilities when it does not need every available operation.

The available types depend on your administrator's configuration and governance
policy. A provided resource may be usable without being yours to edit.

## Configure an agent

Start with **New agent**, or use an available example/template as a draft. Choose
Local when SimpleChat should manage the instructions, knowledge, and actions.
Choose a Foundry type when connecting a remote agent or workflow; controls explain
which behavior remains managed in Foundry.

Give the agent a recognizable display name and a description of its responsibility.
Select a permitted model connection. Custom connection details and additional
configuration are available without making them necessary for an ordinary agent.
To maintain a resource you own, use the native
[personal Endpoints editor]({{ '/guides/personal-model-endpoints/' | relative_url }})
for its provider, authentication, model list, and verified capacity metadata.

For a policy-bound assistant, use assigned knowledge to choose the source
workspaces and then narrow that pool with tags or specific documents. Review
the active documents rather than assuming that selecting a tag adds every file
you expected. User-provided context and assigned URL review remain separate
permissions.

Write instructions that say when to use the selected actions and knowledge. The
instruction-brief drafting command can help produce an initial draft; review it
before saving. Action and knowledge references make those instructions more
specific without expanding the agent's permissions.

## Update agent credentials after a security update

Since **0.261.428**, an agent with an older embedded Azure OpenAI API key, APIM
subscription key, or Foundry service-principal client secret reports
**Agent credentials need updating**. The notice identifies the affected fields.
Use **Update credentials** in the native agent editor to reach its connection
settings, then re-enter the required values and save. The classic editor also
identifies fields requiring replacement.

Since **0.261.429**, chat also provides **Update agent credentials** when the
server confirms that you may edit the affected agent. Since **0.261.431**, a
guided recovery message separates the two tasks. **Update the connection**
contains the compact button that opens that exact agent's **Model & connection**
section in a new tab. **Return to this chat** explains how to select **Retry**
on your message after saving, or start a new conversation. The steps stack on
phones and sit side by side on larger screens.

The message is never retried automatically. Your conversation stays open, and
you do not enter these agent secrets in the chat.

If you cannot edit a group agent, the error asks you to contact a **group owner**.
For an organization-wide agent, it asks you to contact a **site administrator**.
Disabled personal authoring also directs you to a site administrator. A site
Admin role does not bypass group membership, owner-only management policy, or a
group's read-only status. Permissions are checked again when the editor opens
and when changes are saved.

This is not limited to MCP. It affects agent-level custom credentials, not every
saved model connection, workspace identity or action. An agent using an approved
saved model connection can continue using that connection; an inactive legacy
override still requires replacement before it can be used again.

A masked value, unrelated edit or authentication toggle does not re-enable an
old credential. You can explicitly remove an unused credential or choose an
approved saved connection instead. If the agent is read-only for your account,
ask its owner or an administrator with edit permission to update it.

Changing a custom endpoint or service-principal authority also requires
replacement of its saved credential. An unchanged masked value is not permission
to send that credential to a new destination.

Re-entry is not provider-side rotation. If a credential may have been exposed,
replace it at its provider and enter the new value here.

## Configure an action

**New action** opens the normal type chooser. Select the tool the agent needs,
then configure only the connection, authentication, and capability fields that
apply to that type. For example, OpenAPI actions use a specification, while MCP
actions can discover the server's available tools.

MCP actions use remote streamable HTTP, SSE, or WebSocket transports. Local commands
and stdio are retired in every scope, including administrator-managed global actions.
An existing stdio action can still be reviewed or deleted. To use it again, explicitly
select a supported remote transport and provide its endpoint; opening the editor
does not convert the action or run its old command.

For new Microsoft 365 integrations, use a source-specific Microsoft 365 action.
Existing combined Microsoft Graph actions remain editable, but cannot be created,
cloned, or restored after deletion.

If an OpenAPI specification is hosted at a URL, download it first and import its
content. Direct URL import remains disabled; entering the API's base URL is not
the same operation as downloading its specification.

Use a saved reusable identity where appropriate. A field that reports a stored
secret does not reveal its value; leave it unchanged to keep the credential,
replace it deliberately, or use its explicit clear control.

Classic group editors follow the same credential-editing contract from version
**0.261.428**, recorded in `application/single_app/config.py`. When replacing
stored Basic authentication, enter both the username and password.

Connection tests and discovery are separate commands. Saving configuration
does not run the action. If a test fails, resolve the connection or permission
problem rather than assuming that a successful configuration save proves the
remote service is reachable. When a setting is missing or not valid, the test names
it and does not connect. Correct the named settings, then test again.

### Connection destinations and compatibility

Implemented in version: **0.261.435** (`application/single_app/config.py`).

Configurable HTTP actions, Smart HTTP, and remote MCP connections check their
actual destination before opening a service connection. Public services and
legitimate private FQDNs/IPs remain supported, including on-premises services and
Private Link-style DNS. There is no new administrator destination allowlist.
Existing stricter governance policies still apply.

Localhost, loopback, link-local, reserved non-host addresses and cloud
infrastructure destinations are not valid action targets. A hostname resolving
to one of those addresses is also refused. DNS checks are bound to the addresses
used by the client, including new connections after redirects or reconnects.
This does not change the application's own Azure identity authentication.

| Existing setup | What to expect |
|---|---|
| An unchanged public or reachable private service | No mandatory re-save or credential reset. |
| Yamcs behind a remote reverse proxy | Basic proxy authentication remains supported. The remote proxy may use localhost for its own upstream. |
| A Server URL pointing to localhost on SimpleChat | The request is refused. In App Service, localhost means the worker/container, not an operator's workstation or an on-premises server. |
| A service redirecting to another origin | Configure the final service URL. Same-origin redirects and default-port HTTP-to-HTTPS upgrades remain supported; credentials and request bodies are not forwarded to a different origin. |
| An action edited to use a different connector, host, scheme or port | Re-enter or explicitly clear retained credentials before testing or saving. Unchanged-destination credential rotation continues normally. |

Connection tests and discovery require the corresponding action-management and
type permissions. Ordinary execution of an authorized shared action does not
require its caller to become an editor.

Yamcs's reverse-proxy authentication is not a deployment-wide forward proxy.
The guarded clients explicitly refuse HTTP(S) forward-proxy routing rather
than silently bypassing the proxy or allowing it to bypass destination checks.
Deployments using such routing need separate compatibility review before upgrading.
Proxy addresses and credentials are not automatically migrated.

### Personal credentials for shared actions

Since **0.261.333**, shared Yamcs actions can request each invoking user's
personal service or proxy identity. The credential is entered in a private
chat card, not copied into the shared action or agent. These sources preserve
ordinary governance and group membership checks and do not enable personal
authoring for someone whose workspace is disabled. Use the saved action in
chat to check a personal identity, rather than the draft connection test.
See [Use your own credentials with a shared action]({{ '/guides/personal-action-credentials/' | relative_url }}).

## Connect the two without losing a draft

An agent's **Actions** section lists all permitted action types together.
Select an existing action and review its capabilities.

If the needed action does not exist, choose **New action** from that section.
The agent draft stays in this tab's memory while the action editor opens. After
saving the new action, you return to the agent with that action selected.
Save the agent separately to apply the attachment. Cancelling action creation
does not save or replace the agent.

**Call agent** follows this same flow. Choose it as an action type and select its
target; then attach it like any other action. There is no separate Call agent
management section. See [Call another agent]({{ '/guides/call-another-agent/' | relative_url }})
for what context is shared and how nested calls are limited.

## Save and use the agent

Save explicitly when the configuration is ready. Navigation away from an
unfinished editor asks before discarding changes. Failed saves keep the draft
and explain the problem. If another editor changed the record, review the
current configuration before retrying.

Drafts are not browser backups: they are not stored across tab closure or reload.
Keep the tab open when moving from an agent draft to action setup.

After saving, **Use in chat** starts a new conversation with that agent. It does
not change an existing conversation's agent or replace its model configuration
with a manual model selection.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| An agent/action type is unavailable | Check the personal workspace and type-specific governance settings with an administrator. |
| A resource says it is provided | Use it where permitted, but do not expect personal edit/delete controls. |
| An attached resource becomes unavailable | Review the unresolved reference. An unrelated edit should not silently replace it with another resource of the same name. |
| A Foundry agent has no local action controls | Configure tools in Foundry, or choose a Local agent for SimpleChat-managed actions. |
| A save reports a conflict | Keep the draft available, reload/review the current record, and apply the intended changes against that revision. |

## Related

- [Create an agent]({{ '/guides/create-an-agent/' | relative_url }})
- [Create an action]({{ '/guides/create-an-action/' | relative_url }})
- [Create an agent with actions]({{ '/guides/create-an-agent-with-actions/' | relative_url }})
- [Agents and Actions settings]({{ '/admin/agents-actions/' | relative_url }})
