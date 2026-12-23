---
layout: page
title: "OpenAPI"
description: "Full guide for the OpenAPI SimpleChat action."
section: "Reference"
audience: user
---

<!-- action-slug: openapi -->

{% include media.html src="reference/actions-openapi-configuration.png" alt="The API configuration pane showing the OpenAPI specification file picker, the base URL field with a note that it is auto-populated from the spec, the authentication type selector, and a Test Connection button." title="OpenAPI action configuration" capture="Capture OpenAPI Configuration, Authentication Configuration, API Information, and Test Connection. Redact secrets." %}

## What it does

OpenAPI turns a YAML or JSON OpenAPI specification into callable operations. The action can list available APIs, inspect operation details, and call operations by `operationId` with configured authentication.

## When to use it

- **Choose it when** a service has a maintained OpenAPI specification and agents should call several of its operations.
- **Choose something else when** you only need to read a web page or PDF (use Smart HTTP), or the service offers an MCP server (use MCP).

Use OpenAPI when an HTTP API has a maintained OpenAPI spec and users need agents to call multiple documented operations. Do not use it for arbitrary web pages or PDFs; use Smart HTTP. Do not use it for MCP servers; use MCP. Tool-call quality depends on clear operation IDs and parameter schemas.


## Example request

> Look up the status of purchase order PO-2291 in the procurement system.

## What an admin sets up

- The YAML or JSON specification, up to 5 MB, with a server URL.
- No sign-in, an API key, a bearer token, basic sign-in, or an OAuth2 access token, and network access to the API.

## Where it's used

- **Agents** you attach it to, in chat and in workflows whose tasks run those agents.
- **Orchestrate** plans, in a **Use an action** step, when your admins turn on **Enable Action Access**.

## Before you start

- An OpenAPI specification file in YAML or JSON, max 5 MB according to the modal help.
- A server URL in the spec's `servers` list. The Modern interface populates the API base URL from that spec value and keeps it read-only unless **Override base URL** is enabled.
- Authentication details: no auth, API key, bearer token, basic auth, OAuth2 access token, or compatible reusable identity.
- A decision about which operations to expose. An empty allow-list keeps the backward-compatible behavior where all operations are enabled.
- Agents/actions enabled with [`enable_semantic_kernel`]({{ '/admin/agents-actions/' | relative_url }}).

## Configure the action

1. Choose **OpenAPI**.
2. Upload **OpenAPI Specification File**. The Modern interface picker shows the selected or imported file name and a **Replace file** button instead of the browser's native empty file text.
3. Review **API base URL** from the spec. Turn on **Override base URL** only when the deployed API is hosted somewhere else.
4. Read the **API Information** panel after parsing.
5. Enable only the operations the agent should call, or use **Enable all** and **Disable all** to manage the list quickly. Selections are stored in `additionalFields.allowed_operations`; an empty list means every operation is enabled for compatibility.
6. Choose **Authentication Type**: **No Authentication**, **API Key**, bearer token, **Basic Auth**, or **OAuth2**.
7. For API key auth, choose **Location**, fill **Key Name**, and fill **API Key**.
8. For bearer, basic, or OAuth2 auth, fill the shown token, username/password, or access token fields.
9. Use **Validate and test** in **Authentication**.

OpenAPI runtime registration and direct calls both enforce `allowed_operations`, so a disabled operation is rejected before an HTTP request is sent.

The Modern interface editor no longer offers ad hoc custom fields. Use **Advanced → JSON** only to review preserved legacy values.

### Testing an unsaved or edited action

As of **0.261.349**, a no-auth Modern interface draft can be connection-tested before saving.
When a saved action is switched to **No Authentication**, the test does not reuse
its stored auth credentials. The saved action changes only when you save.
Invalid credential-clear requests return a specific preparation error rather
than attempting a connection.

An OpenAPI connection test loads the specification and probes the base URL; it
does not call a selected operation or prove an agent can use it. Qualify the
intended operation separately and inspect its actual tool result.

Since **0.261.435**, connection tests and operation requests use a destination
guard that permits legitimate public/private services but refuses localhost,
loopback, link-local and cloud infrastructure targets, including DNS aliases.
Tests check the base response headers without downloading an unbounded page.
Changing the connection origin cannot silently reuse a stored masked credential.
Use the final API URL if the service redirects across origins.
See [connection compatibility]({{ '/guides/workspace-agents-and-actions/' | relative_url }}#connection-destinations-and-compatibility)
before upgrading an existing integration.

## What a reply's status means

From **1.0.249**, chat orchestration reads the HTTP status of an operation that did not succeed:

| Status | What the plan does |
|---|---|
| 404 or 410 to a GET or HEAD | Treats it as the service's answer: what was asked for was not found. The step completes and the reply can say so. |
| 404 or 410 to any other method | The change was not made, so the call failed and the step fails. Steps that depend on it do not run. |
| Any other error to a GET or HEAD | The call failed. When every call of the step failed, the step fails, and a revised plan is told the status. Otherwise the step completes and the answer is told which call failed. |
| Any other error to any other method | The change was not made, so the step fails, whatever its other calls returned (from **1.0.259**). After a 400 or 422, the step completes if the same operation then succeeds with a corrected request. |

An action is read-only when every operation in its specification is GET or HEAD. A failed
step of a read-only action is tried again without asking you to confirm. If the specification
holds any other operation, even one you turned off, a retry asks first. To get the read-only
behavior, upload a specification that holds only the read operations.

## Example prompts

- "List the available API operation IDs for this action."
- "Call the customer status endpoint for account 12345 and summarize the response."
- "Get operation details for createIncident before using it."

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Operation names are hard for the agent to choose | The spec has missing or ambiguous operation IDs. | Improve operation IDs and summaries, then re-upload. |
| Authentication fails | Wrong auth type, header name, token, or query parameter is configured. | Match modal auth fields to the API security scheme. |
| A needed operation is missing | The operation switch is off or **Disable all** was used. | Re-enable the operation and save. |
| The reply says nothing was found, and you expected data | The service answered 404 or 410. Some services do this for an empty search; a wrong base URL gives the same status. | Check the search values first, then the base URL and path. |
| Spec upload fails | File is invalid JSON/YAML or too large. | Validate the spec and keep it under the documented upload limit. |

## Related

- [MCP](../mcp/)
- [Smart HTTP](../smart-http/)
- [Actions reference index]({{ '/reference/actions/' | relative_url }})
