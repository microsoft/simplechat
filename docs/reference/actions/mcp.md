---
layout: page
title: "MCP"
description: "Full guide for the MCP SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: mcp -->

{% include media.html src="reference/actions-mcp-configuration.png" alt="The MCP Server configuration pane showing the preconfigured server template selector, server preset, transport and endpoint fields, the authentication method, and a custom headers JSON box noting header values are treated as secrets." title="MCP action configuration" capture="Capture MCP Server, Authentication, Tool Exposure, Timeouts and Retries, Discover Tools, and Test Connection. Redact secrets." %}

## What it does

MCP connects SimpleChat to a remote Model Context Protocol server and exposes selected server tools to agents. Supported transports are streamable HTTP, server-sent events (SSE), and WebSocket. The action can discover tool metadata and call configured tools by name.

As of **0.261.029**, stdio and local process command, argument, and environment configuration are removed for every role and scope, including Admin and global actions.

## When to use it

- **Choose it when** a provider already runs an MCP server and agents should use its tools.
- **Choose something else when** a single REST API has a stable OpenAPI specification: OpenAPI is simpler.

Use MCP when a provider already exposes an MCP server and agents should use those tools through a standard protocol. Do not use MCP for a single REST API with a stable OpenAPI spec; OpenAPI is simpler. Do not expose every discovered tool by default if the server has broad or sensitive capabilities.

## Example request

> Use the ticketing tools to open a ticket for the printer on floor 3 and tell me its number.

## What an admin sets up

- A remote server reachable over streamable HTTP, server-sent events, or WebSocket, and allowed by destination policy.
- Its sign-in, such as a bearer token, API key, or the app's managed identity, and which of its tools to allow.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- A remote MCP server endpoint reachable from the SimpleChat environment and permitted by destination policy.
- Transport choice: **Streamable HTTP**, **Server-Sent Events**, or **WebSocket**.
- Auth details when required: bearer token, API key header, basic auth, reusable identity, or custom headers.
- Tool exposure policy: load tools, optional prompts, allowed tool names, and large-result handling.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).


## Configure the action

1. Choose **MCP**.
2. Select a **Server template** if one fits. Ready-to-use servers, such as Microsoft Learn, supply the endpoint and imply the compatibility profile. Vendor compatibility profiles, such as Splunk, apply transport and compatibility defaults while you provide the endpoint.
3. Choose **Transport** and fill **Endpoint** when the selected template does not fix it.
4. Choose **Authentication Method** and fill the shown auth fields or **Custom Headers (JSON)**.
5. Set **Load tools**, **Load prompts**, **Validate tool arguments**, and **Large Result Policy**.
6. Use **Discover Tools** against the current endpoint, transport, and auth before saving. Discovery records tool metadata, prompt metadata, and SHA-256 fingerprints for approval.
7. Review the discovered tools, then choose which approved tools to expose. Re-run discovery after endpoint, transport, authentication, prompt loading, or allowed tool names change.
8. Set **Request Timeout**, **Connect Timeout**, **SSE Read Timeout**, **Retry Count**, and **Retry Backoff**.
9. Use **Validate and test** in **Authentication**.

The Modern interface editor no longer offers ad hoc custom fields. Use **Advanced → JSON** only to review preserved legacy values.

### Testing and discovery without saving

As of **0.261.349**, new no-auth Modern interface drafts can test a connection or discover tools
without first being saved. Switching a saved action to no authentication does not
restore inactive stored auth values. Custom headers are independent: remove a
header explicitly if it should no longer be sent.

Discovery displays its success or failure next to the control, including safe
preparation errors. Neither testing nor discovery invokes tools or automatically
saves the action. Discovery updates the draft's approved tool metadata; saving
remains a separate decision. A successful probe does not qualify a tool's actual
output or authorize replaying a failed operation.

Since **0.261.435**, all three remote transports also enforce a mandatory
destination safety boundary, even when the optional destination allowlist is
off. A public/private FQDN may be used, but its actual connection cannot reach
loopback, link-local or cloud infrastructure addresses. Existing stricter MCP
governance remains in force. Discovery/testing needs the corresponding editing
permission, and changing a stored action's connection origin cannot silently
carry its old credentials to the new server.
See [connection compatibility]({{ '/guides/workspace-agents-and-actions/' | relative_url }}#connection-destinations-and-compatibility)
for existing-action, redirect and proxy considerations.

### Understanding tool execution outcomes

As of **0.261.371**, an MCP server's protocol-level tool error is recorded as a
failed invocation, even when the server returns content rather than raising a
transport exception. Local argument, configuration, and permission rejections
also retain their failed outcome in reasoning and tool citations.

After a reply, expand its tool disclosure in **Sources** to inspect the outcome,
safe error message, arguments, and any returned evidence. Connection or discovery
success does not mean a later tool call succeeded.

A tool may successfully return business data with fields named `error` or
`success`; those fields alone do not signal an execution failure. Server-reported
tool errors are not automatically replayed. Configured transport retries remain
separate, and this behavior does not force an agent to select MCP instead of
another available tool.

From **1.0.259**, a chat orchestration step fails when a tool that can make changes returned an
error and no later call made up for it, even when other tools returned data. A tool counts as
read-only when its definition has the `readOnlyHint` annotation set to true. A failed call of a
read-only tool does not fail a step in which other calls returned data.

## Tool fingerprint pinning

Saving a new or materially changed MCP action is blocked until discovery has approved the current server manifest. SimpleChat computes a stable SHA-256 fingerprint from each tool's original name, description, input schema, output schema, and annotations, and from each prompt's name, description, and arguments. The approved manifest is stored in `additionalFields.mcp_tool_fingerprints` with the approved tool list.

At runtime, pinned actions compare the live server manifest with the approved fingerprints before tools are registered. Tools whose hashes still match can run. New, changed, or removed tools and prompts are treated as drift; new or changed tools are not registered until an owner reviews the diff and rediscovers the server.

The Actions and Agents lists show a **Tools changed — review** badge when stored drift metadata exists. The editor summarizes new, changed, removed, and prompt drift so owners can decide whether to re-approve by rediscovery.

Existing MCP actions that have no approved fingerprints are treated as unpinned legacy actions. They can continue to run until they are saved with a connection-affecting change, at which point discovery and approval are required.

## Retired stdio actions

Existing stdio actions remain visible with an unsupported status, but they cannot discover tools, test a connection, or execute. Opening or cancelling an edit does not change them. SimpleChat neither selects HTTP for them automatically nor deletes them during migration.

To keep an action, explicitly select a supported remote transport and supply a valid endpoint for an approved, separately operated MCP server. Review authentication, headers, timeouts, and tool exposure, then test and save the remote configuration under current governance. SimpleChat does not start a local server command as a replacement. The HTTP-based local development server is unchanged.

If an action is no longer needed, explicitly delete it. Omitting a retired action from a bulk save does not delete it, and migration retains unsupported or failed records. Owners can inspect and delete their retired actions even when MCP-usage governance prevents execution; personal ownership, group-management permissions, and Admin requirements still apply. Reconfiguration must pass normal governance.

## Authorization and destination policy

Save, discovery, connection testing, and runtime use share the same MCP authorization rules. The server determines an action's scope from its authorized storage location and evaluates the current user or established workflow identity against current settings, including when a tool was previously cached.

Environment-enforced destination restrictions are a minimum that Admin Settings cannot relax. Settings may tighten those restrictions. A previously successful connection test does not grant ongoing access after policy or caller permissions change.

## Example prompts

- "Use the GitHub MCP tool to summarize open issues labeled customer-impact."
- "Call the approved search tool from this MCP server and compare the top results."
- "List the tools exposed by this MCP action before deciding which one to call."

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Discovery finds too many tools | **Allowed Tool Names** is blank. | Add one approved tool name per line. |
| Saving is blocked | Discovery has not approved the current endpoint, transport, auth, tools, and prompts. | Run **Discover Tools**, review the metadata, then save. |
| Tools changed badge appears | The live server manifest no longer matches the approved fingerprints. | Open the action, review drift, rediscover tools, and save if the changes are trusted. |
| Tool calls fail on arguments | Arguments do not match the discovered schema. | Enable **Validate tool arguments** and rediscover tools. |
| SSE connections time out | Read timeout is too low or a proxy interrupts the stream. | Increase **SSE Read Timeout** and verify the network path. |
| An existing action is marked unsupported | It uses the retired stdio transport. | Explicitly configure a supported remote transport and endpoint, or delete the action. Admin/global scope does not restore stdio support. |
| A remote action is denied after previously working | Current caller permissions or destination policy no longer allow it. | Review both deployment environment restrictions and current Admin Settings; settings cannot override an environment restriction. |

## Related

- [OpenAPI](../openapi/)
- [Actions reference index]({{ '/reference/actions/' | relative_url }})
- [Workspace identities]({{ '/admin/workspaces/' | relative_url }})
- [MCP destination governance]({{ '/admin/governance/' | relative_url }}#mcp-governance)
