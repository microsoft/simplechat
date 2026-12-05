# Agent Action Selection Context

## Overview

Implemented in version: **1.0.1**

Local agents receive a concise action-selection section in their instructions after SimpleChat has applied the action's existing scope, governance, approval, recovery, and runtime-loading checks. This lets an action author describe the action once instead of repeating its purpose in every agent's instructions.

## Authoring action context

The V2 Action Editor's **Agent selection context** panel has optional fields for:

- Purpose
- Use when
- Avoid when
- Prerequisites
- Side effects
- Example request

The saved manifest stores these fields under the optional `agent_context` object. Existing action records remain valid and do not need to be edited. The editor's **Metadata supplied to assigned agents** preview shows the action description, authored context, enabled MCP tools, and enabled OpenAPI operations that are available to an assigned agent.

## Runtime behavior and safety

Only actions that have already passed the existing scope, governance, approval, recovery, and load checks contribute context. Disabled, unauthorized, unavailable, and failed actions are not included.

For MCP actions, SimpleChat includes the enabled cached tool names, descriptions, and declared input/output field names. For OpenAPI actions, it includes only enabled operations together with their descriptions, declared parameters, and response status codes. Credentials, endpoints, connection strings, and arbitrary configuration fields are not included.

The instruction tells the model to call an action only when its selection context matches the request and to answer without an action when none applies. The feature does not change action approval or execution rules.

## Validation

The focused offline coverage verifies:

- Similar actions can provide different use/avoid guidance.
- Context carries the facts needed to distinguish a request that matches one action from a request that matches neither action.
- Only allowed MCP tools and OpenAPI operations are represented.
- Secret values are excluded.
- Existing manifests remain valid without `agent_context`.
