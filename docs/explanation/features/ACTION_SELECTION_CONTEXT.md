# Agent Action Selection Context

## Overview

Implemented in version: **1.0.209**

Local agents receive a concise action-selection section in their instructions after SimpleChat has applied the action's existing scope, governance, approval, recovery, and runtime-loading checks. This lets an action author describe the action once instead of repeating its purpose in every agent's instructions.

## Authoring action context

The V2 Action Editor's **Agent selection context** panel has optional fields for:

- Purpose
- Use when
- Avoid when
- Prerequisites
- Side effects
- Example request

The saved manifest stores these fields under the optional `agent_context` object, together with a server-stamped hash. Existing action records remain valid and do not need to be edited.

The Action Editor renders the owner-guidance preview on the server, using the same normalization and length rules as storage. It shows only the owner-authored fields. Callable function names are added only after the action loads; MCP and OpenAPI descriptions, schemas, and other remote text stay in the existing tool definitions rather than moving into agent instructions.

## Runtime behavior and safety

Only actions that have already passed the existing scope, governance, approval, recovery, and load checks contribute context. Disabled, unauthorized, unavailable, and failed actions are not included. The reference uses the exact function names exposed by the loaded kernel plugin, so its names match the calls an agent can make.

The reference contains only hash-verified, owner-authored `agent_context` fields. It is bounded to 6,000 characters across all loaded actions, has a fixed order, and marks a partial final entry as truncated. Tool descriptions, input/output schemas, and MCP/OpenAPI metadata remain in their existing Semantic Kernel tool definitions, where existing authorization and MCP fingerprint checks already protect them. Credentials, endpoints, connection strings, and arbitrary configuration fields are not included.

For MCP actions, changing owner guidance requires the same rediscovery and approval as changing the selected tools. At load time, a mismatched guidance hash is omitted and logged. The reference tells the model to call an action only when its selection context matches the request and to answer without an action when none applies. The feature does not change action approval or execution rules.

## Validation

The focused offline coverage verifies:

- Only successfully loaded functions appear, including runtime aliases.
- Guidance with a mismatched hash is omitted and logged.
- MCP guidance edits require rediscovery and approval; unchanged legacy MCP approvals remain valid.
- Personal, group, and global actions preserve owner guidance through save/read round trips.
- The total reference budget truncates deterministically.
- The server-rendered editor preview excludes remote MCP/OpenAPI text.
- Existing manifests remain valid without `agent_context`.
