---
title: "Release notes"
description: "SimpleChat release notes index with latest updates and links to archived release pages."
section: "Reference"
layout: page
permalink: /explanation/release_notes/
---

<!-- Generated from docs/explanation/release_notes.md by scripts/build_release_notes_pages.py. Regenerate with: python scripts/build_release_notes_pages.py -->

# Release notes

<!-- BEGIN release_notes.md BLOCK -->

For feature-focused and fix-focused drill-downs by version, see [Features by Version](https://github.com/microsoft/simplechat/tree/main/docs/explanation/features) and [Fixes by Version](https://github.com/microsoft/simplechat/tree/main/docs/explanation/fixes).

### **(v1.0.XXX)**

#### Bug Fixes

*   **A Search That Finds Nothing Is No Longer Reported as Failed**
    *   When an agent searched a service and the service answered that nothing matched (for example, HTTP 404 from a report service), the answer said the search "failed to complete". The tool call was recorded as failed with no result, and the agent step gave the answer no note of what the service replied. A saved workflow would have counted the call as a failed task.
    *   A plugin now states at the source that a read was answered "not there", as a typed result that is not an error (`outcome: not_found`). OpenAPI (404 or 410 to a GET or HEAD), Blob Storage (list and read), Bitbucket and Log Analytics (no rows) build it. A write whose target is not there is still a failed call. Microsoft 365 keeps its closed code.
    *   Every route reads it: an agent step keeps the result and gives the answer the same server note and observation an action step does, a chat agent shows the call as answered, and a workflow task is not failed for it. The action step reads the same typed field.
    *   (Ref: `functions_call_outcomes.py`, `openapi_plugin.py`, `blob_storage_plugin.py`, `bitbucket_plugin.py`, `log_analytics_plugin.py`, `functions_orchestration_actions.py`, `functions_orchestration_adapters.py`, `functions_orchestration_operations.py`, `test_not_found_result_all_routes.py`, `NOT_FOUND_RESULT_ALL_ROUTES_FIX.md`)

*   **An Error an Action Returns Is a Failed Call in Chat, Workflows and Every Orchestration Step**
    *   When an action returned an error without reporting the call as failed, the orchestration action step counted the call as failed, but a chat agent, a saved workflow and an agent step counted it as answered. Blob Storage, Log Analytics and Microsoft 365 errors are examples. A workflow task could succeed while its tool call had failed. Only OpenAPI and MCP reported their failures.
    *   Every action now types the error it returns as a failed call (`outcome: failed`), keeping its own fields. The invocation logger sets each tool call's record from one rule that every route reads. The action step no longer reads a service's own data as an error.
    *   A failed call that a later call made good is not counted, by one shared rule. Either the same call answered, or a call refused for its arguments was corrected. A workflow whose agent fixed a refused query still succeeds.
    *   (Ref: `functions_call_outcomes.py`, `plugin_invocation_logger.py`, `functions_orchestration_actions.py`, `functions_orchestration_adapters.py`, `functions_workflow_validation.py`, `functions_m365_operations.py`, `functions_argument_refusal.py`, the action plugins, `test_plugin_error_result_one_rule.py`, `PLUGIN_ERROR_RESULT_ONE_RULE_FIX.md`)

This page includes the latest release notes inline. Older release sections are split into smaller pages by minor series.

## Version index

| Version | Page |
| --- | --- |
| v1.0.305 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.304 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.303 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.302 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.301 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.300 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.299 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.298 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.297 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.296 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.295 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.294 | [Release notes index]({{ '/explanation/release_notes/' | relative_url }}) |
| v1.0.293 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.292 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.291 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.290 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.289 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.288 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.287 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.286 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.285 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.284 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.283 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.282 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.281 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.277 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.275 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.274 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.273 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.271 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.270 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.269 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.268 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.267 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.262 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.261 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.259 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.257 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.256 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.255 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.254 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.253 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.252 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.250 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.249 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.248 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.247 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.242 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.240 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.238 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.236 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.235 | [Release notes 1.0.293 – 1.0.235]({{ '/explanation/release-notes/v1.0-part-1/' | relative_url }}) |
| v1.0.234 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.233 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.232 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.231 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.230 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.229 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.228 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.224 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.223 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.222 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.221 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.220 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.218 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.217 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.216 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.215 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.214 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.213 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.212 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.211 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.210 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.209 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.208 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.207 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.206 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.205 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.201 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.200 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.198 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.195 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.194 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.193 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.190 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.189 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.187 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.186 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.185 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.184 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.183 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.182 | [Release notes 1.0.234 – 1.0.182]({{ '/explanation/release-notes/v1.0-part-2/' | relative_url }}) |
| v1.0.181 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.180 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.179 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.178 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.177 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.176 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.175 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.170 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.169 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.168 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.167 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.166 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.165 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.164 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.162 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.161 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.160 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.159 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.158 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.156 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.147 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.145 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.142 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.139 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.135 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.133 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.132 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.131 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.130 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.129 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.128 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.127 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.126 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.116 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.106 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.105 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.104 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.102 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.101 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.100 | [Release notes 1.0.181 – 1.0.100]({{ '/explanation/release-notes/v1.0-part-3/' | relative_url }}) |
| v1.0.99 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.98 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.97 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.96 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.95 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.93 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.92 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.90 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.89 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.88 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.87 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.86 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.85 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.83 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.82 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.78 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.76 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.75 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.74 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.72 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.69 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.67 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.64 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.62 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.61 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.57 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.56 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.55 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.51 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.50 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.48 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.47 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.46 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.42 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.38 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.28 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.27 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.26 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.23 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.19 | [Release notes 1.0.99 – 1.0.19]({{ '/explanation/release-notes/v1.0-part-4/' | relative_url }}) |
| v1.0.18 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.16 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.11 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.9 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.8 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.7 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.6 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.4 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.3 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.2 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.1 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v1.0.0 | [Release notes 1.0.18 – 1.0.0]({{ '/explanation/release-notes/v1.0-part-5/' | relative_url }}) |
| v0.261.559 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.557 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.556 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.555 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.554 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.553 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.552 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.551 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.550 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.549 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.547 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.546 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.545 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.544 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.543 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.542 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.541 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.540 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.539 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.538 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.536 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.535 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.533 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.532 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.531 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.530 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.527 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.526 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.525 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.524 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.523 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.522 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.521 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.520 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.518 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.517 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.516 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.515 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.514 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.513 | [Release notes 0.261.559 – 0.261.513]({{ '/explanation/release-notes/v0.261-part-1/' | relative_url }}) |
| v0.261.512 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.511 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.510 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.509 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.508 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.507 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.506 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.505 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.504 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.503 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.502 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.501 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.500 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.499 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.498 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.497 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.496 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.495 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.494 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.493 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.492 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.491 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.488 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.487 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.486 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.485 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.484 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.483 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.481 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.479 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.476 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.475 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.474 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.473 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.472 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.471 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.470 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.465 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.464 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.454 | [Release notes 0.261.512 – 0.261.454]({{ '/explanation/release-notes/v0.261-part-2/' | relative_url }}) |
| v0.261.452 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.451 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.448 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.442 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.441 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.438 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.436 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.433 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.429 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.428 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.424 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.422 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.421 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.420 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.419 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.410 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.408 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.392 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.390 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.385 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.381 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.379 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.378 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.333 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.315 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.309 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.308 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.306 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.305 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.304 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.303 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.302 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.301 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.300 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.299 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.298 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.297 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.296 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.295 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.293 | [Release notes 0.261.452 – 0.261.293]({{ '/explanation/release-notes/v0.261-part-3/' | relative_url }}) |
| v0.261.292 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.291 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.290 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.289 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.288 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.287 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.286 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.285 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.284 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.283 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.282 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.280 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.279 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.278 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.277 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.276 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.275 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.274 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.271 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.270 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.269 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.268 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.267 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.265 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.264 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.263 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.262 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.261 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.260 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.259 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.258 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.257 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.256 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.253 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.252 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.251 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.250 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.248 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.247 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.246 | [Release notes 0.261.292 – 0.261.246]({{ '/explanation/release-notes/v0.261-part-4/' | relative_url }}) |
| v0.261.245 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.244 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.243 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.242 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.241 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.240 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.239 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.238 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.237 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.236 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.235 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.234 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.233 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.232 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.231 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.230 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.229 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.228 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.227 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.226 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.225 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.224 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.223 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.222 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.221 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.220 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.219 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.218 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.217 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.216 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.215 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.214 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.213 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.212 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.210 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.209 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.208 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.207 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.205 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.204 | [Release notes 0.261.245 – 0.261.204]({{ '/explanation/release-notes/v0.261-part-5/' | relative_url }}) |
| v0.261.203 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.202 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.201 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.200 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.199 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.195 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.194 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.193 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.192 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.191 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.190 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.189 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.188 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.187 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.186 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.185 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.184 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.183 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.182 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.181 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.180 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.179 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.178 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.177 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.176 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.175 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.174 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.173 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.172 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.171 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.170 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.169 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.168 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.167 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.166 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.165 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.164 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.163 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.162 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.161 | [Release notes 0.261.203 – 0.261.161]({{ '/explanation/release-notes/v0.261-part-6/' | relative_url }}) |
| v0.261.160 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.159 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.158 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.157 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.156 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.155 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.154 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.153 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.152 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.151 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.150 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.149 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.148 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.147 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.146 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.145 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.144 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.143 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.142 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.141 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.140 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.139 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.138 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.137 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.136 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.135 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.134 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.133 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.132 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.131 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.129 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.128 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.127 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.123 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.104 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.102 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.100 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.099 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.098 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.096 | [Release notes 0.261.160 – 0.261.096]({{ '/explanation/release-notes/v0.261-part-7/' | relative_url }}) |
| v0.261.095 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.093 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.092 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.091 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.090 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.089 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.088 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.087 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.086 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.085 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.084 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.083 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.082 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.081 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.074 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.071 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.070 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.065 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.064 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.063 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.062 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.061 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.060 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.059 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.058 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.057 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.056 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.055 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.054 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.053 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.052 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.051 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.050 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.049 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.048 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.047 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.046 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.045 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.044 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.043 | [Release notes 0.261.095 – 0.261.043]({{ '/explanation/release-notes/v0.261-part-8/' | relative_url }}) |
| v0.261.042 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.041 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.040 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.039 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.038 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.037 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.036 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.035 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.034 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.033 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.032 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.031 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.030 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.029 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.028 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.027 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.026 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.025 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.024 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.023 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.022 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.021 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.020 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.019 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.018 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.017 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.016 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.015 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.014 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.013 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.012 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.011 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.010 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.009 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.008 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.007 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.006 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.005 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.004 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.003 | [Release notes 0.261.042 – 0.261.003]({{ '/explanation/release-notes/v0.261-part-9/' | relative_url }}) |
| v0.261.002 | [Release notes 0.261.002 – 0.261.001]({{ '/explanation/release-notes/v0.261-part-10/' | relative_url }}) |
| v0.261.001 | [Release notes 0.261.002 – 0.261.001]({{ '/explanation/release-notes/v0.261-part-10/' | relative_url }}) |
| v0.260.025 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.024 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.023 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.021 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.020 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.019 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.018 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.017 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.016 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.015 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.014 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.013 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.012 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.011 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.010 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.009 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.008 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.007 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.006 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.005 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.004 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.003 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.002 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.260.001 | [Release notes 0.260 series]({{ '/explanation/release-notes/v0.260/' | relative_url }}) |
| v0.250.231 | [Release notes 0.250 series]({{ '/explanation/release-notes/v0.250/' | relative_url }}) |
| v0.250.230 | [Release notes 0.250 series]({{ '/explanation/release-notes/v0.250/' | relative_url }}) |
| v0.250.229 | [Release notes 0.250 series]({{ '/explanation/release-notes/v0.250/' | relative_url }}) |
| v0.250.001 | [Release notes 0.250 series]({{ '/explanation/release-notes/v0.250/' | relative_url }}) |
| v0.241.007 | [Release notes 0.241 series]({{ '/explanation/release-notes/v0.241/' | relative_url }}) |
| v0.241.006 | [Release notes 0.241 series]({{ '/explanation/release-notes/v0.241/' | relative_url }}) |
| v0.241.002 | [Release notes 0.241 series]({{ '/explanation/release-notes/v0.241/' | relative_url }}) |
| v0.241.001 | [Release notes 0.241 series]({{ '/explanation/release-notes/v0.241/' | relative_url }}) |
| v0.239.002 | [Release notes 0.239 series]({{ '/explanation/release-notes/v0.239/' | relative_url }}) |
| v0.237.049 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.011 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.009 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.007 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.006 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.005 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.004 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.003 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.237.001 | [Release notes 0.237 series]({{ '/explanation/release-notes/v0.237/' | relative_url }}) |
| v0.235.025 | [Release notes 0.235 series]({{ '/explanation/release-notes/v0.235/' | relative_url }}) |
| v0.235.012 | [Release notes 0.235 series]({{ '/explanation/release-notes/v0.235/' | relative_url }}) |
| v0.235.003 | [Release notes 0.235 series]({{ '/explanation/release-notes/v0.235/' | relative_url }}) |

## Latest release notes

### **(v1.0.305)**

#### Bug Fixes

*   **Screening Publication No Longer Imports the Document Module**
    *   Publishing screened content reads the document module's storage, search and embedding helpers from the module that calls it, instead of importing `functions_documents`, which imports it.
    *   Screened documents are published, re-read and indexed as before. The import layering guard's allow-list loses one link.
    *   (Ref: `content_screening/publication.py`, `functions_documents.py`, `import_layers.json`, `test_screening_publication_layering.py`, `IMPORT_LAYERING_C_PUBLICATION_FIX.md`)

### **(v1.0.304)**

#### Bug Fixes

*   **Search, Source Discovery and Provenance No Longer Import the Document Module**
    *   Search and document source discovery read the revision-family and tag filter helpers from two new modules below `functions_documents`, instead of importing `functions_documents`, which imports them.
    *   `functions_documents` no longer imports document provenance. It stamps origins with `apply_document_provenance`, now in `functions_document_origin`, and the personal document route passes provenance's summary reader to `get_document` when a read asks for a summary.
    *   Documents are read, searched, stamped and summarized as before. The import layering guard's allow-list goes from 42 to 34 links.
    *   (Ref: `functions_document_revisions.py`, `functions_document_tag_filters.py`, `functions_document_origin.py`, `functions_documents.py`, `functions_search.py`, `functions_document_source_discovery.py`, `route_backend_documents.py`, `import_layers.json`, `test_document_layering.py`, `IMPORT_LAYERING_C_FIX.md`)

### **(v1.0.303)**

#### Bug Fixes

*   **Collaboration Storage and Orchestration Recovery No Longer Import the Modules Above Them**
    *   Collaboration storage imported orchestration (to delete a shared conversation's Orchestrate backing), saved Analyze, chat operations and chat content review. Orchestrating in a shared conversation imported recovery, the orchestration bootstrap, saved Analyze and chat operations. Plan revision imported recovery, and recovery imported the bootstrap.
    *   The lease helpers, the chat Analyze cleanup and the chat file cleanup moved to three small modules below their users. Deleting a shared conversation's Orchestrate backing moved to its own module above them. Collaboration deletion now takes that deletion as a required argument from the retention policy and the collaboration route, and recovery's checkpoint cleanup takes its output cleanup as a required argument, which every caller already passed.
    *   Conversations, shared conversations and their backings are deleted, retained and cleaned up as before. The import layering guard's allow-list goes from 52 to 42 links.
    *   (Ref: `functions_orchestration_leases.py`, `functions_chat_analysis_cleanup.py`, `functions_chat_message_blob_files.py`, `functions_orchestration_backing_deletion.py`, `functions_collaboration.py`, `functions_orchestration_recovery.py`, `import_layers.json`, `test_orchestration_collaboration_layering.py`, `IMPORT_LAYERING_ORCHESTRATION_COLLABORATION_FIX.md`)

### **(v1.0.302)**

#### Bug Fixes

*   **Live Dictation Connects Behind App Service**
    *   Live dictation and **Test live dictation** were refused by SimpleChat's own same-origin check behind App Service. Browsers send no fetch metadata on WebSocket handshakes, and the app saw itself on http while the page was on https at the same host. A WebSocket handshake is now compared with the scheme the site is really served at: the front end's forwarded scheme, or https on App Service. An http page on the site's own host is still refused when the site is served over https.
    *   The blocked-request log record now shows what was compared, so a proxy that changes the scheme or host shows itself.
    *   The spoken-replies and dictation model pickers no longer show the image generation migration note.
    *   (Ref: `app.py`, `route_backend_v2.py`, `test_live_dictation_websocket_origin.py`, `LIVE_DICTATION_WEBSOCKET_ORIGIN_FIX.md`)

### **(v1.0.301)**

#### Bug Fixes

*   **Live Dictation Needs No App Service Setting**
    *   App Service on Linux always accepts WebSockets, so there is nothing to turn on for live dictation. The docs and the **Test live dictation** check no longer ask for the App Service **Web sockets** setting, which applies to Windows apps only.
    *   When the test reports Blocked, it now points at what can refuse WebSockets: Application Gateway, Front Door, API Management, or a proxy or firewall in front of SimpleChat.
    *   The deployers no longer set the Windows-only setting. Existing deployments need no change.
    *   (Ref: `liveDictationProbe.ts`, `deployers/bicep`, `deployers/terraform`, `deployers/azurecli`, `test_live_dictation_streaming.py`, `LIVE_DICTATION_LINUX_WEBSOCKETS_GUIDANCE_FIX.md`)

### **(v1.0.300)**

#### New Features

*   **Choose the Speech and Transcription Models in AI Connections**
    *   Admin Settings > Audio & Video > Voice adds **Spoken replies model** and **Dictation transcription model**. Each lists models from AI Connections; leaving it on **Azure Speech settings above** keeps the Speech resource.
    *   A new **Azure Speech (MAI voices and transcription)** connection type brings MAI-Voice (spoken replies, with HD and SD) and MAI-Transcribe 2.5 and 2 (dictation) into AI Connections, with a key or managed identity. MAI models are in preview.
    *   OpenAI audio deployments such as `gpt-4o-mini-tts` and `gpt-4o-transcribe` on Azure OpenAI or Foundry connections can be chosen too. An OpenAI voice has one quality, so no HD or SD choice is shown.
    *   Speech models are used only for speech; they never appear in the chat, image or embedding defaults. SimpleChat makes every call, so the browser still talks only to SimpleChat.
    *   With a dictation transcription model chosen, voice input records and uploads to it; live dictation runs only on the Speech resource, and **Test live dictation** says so.
    *   (Ref: `functions_speech_capabilities.py`, `functions_speech_connections.py`, `functions_ai_connections.py`, `route_backend_tts.py`, `route_backend_speech.py`, `route_backend_models.py`, `admin_settings_fields.py`, `CapabilityModelPicker.tsx`, `ModelConnectionsManager.tsx`, `test_speech_provider_choice.py`, `SPEECH_PROVIDER_CHOICE.md`)

### **(v1.0.299)**

#### New Features

*   **Live Dictation You Can Edit While You Speak**
    *   Voice input now shows your words in the box as you say them. You can click anywhere in the box and edit while you keep talking: your changes stay where you made them, and new words keep arriving where dictation started.
    *   Words still being recognized show in a lighter color until they are final. Finishing delivers what you just said; **Esc** stops at once; Cancel removes only the dictated words and keeps what you typed.
    *   Works the same in the chat composer, Ask AI, and the classic chat and form fields. Classic chat still sends a dictated turn as a voice turn after its short countdown.
    *   Recognition runs through SimpleChat: the browser streams the microphone to SimpleChat over a WebSocket, and SimpleChat recognizes it with its own key or managed identity. The browser never connects to the Speech resource or receives a credential for it, so live dictation works when Speech is reachable only on a private network.
    *   Live dictation needs App Service **Web sockets**. New deployments turn them on; turn them on in an existing deployment, and allow WebSockets in any Application Gateway, Front Door or API Management in front of SimpleChat. Without them, or when a session can't start, voice input records and uploads as before.
    *   **Test live dictation** in the Voice section of Admin Settings (both admin pages) opens a WebSocket from your browser to SimpleChat and reports Connected, Blocked (with the steps to fix it) or Not configured.
    *   Sessions last up to three minutes, two per user at a time. Sessions don't hold request threads: each worker process runs all of its sessions on one thread, up to 64 per process, and a recycling worker lets open sessions finish their words first. At the default gunicorn settings one instance went from 8 live sessions at once to 100 in testing, with chat latency unchanged.
    *   (Ref: `functions_live_dictation.py`, `functions_wsgi_websocket.py`, `route_backend_speech.py`, `liveDictation.ts`, `dictationEngines.ts`, `useDictation.ts`, `VoiceInput.tsx`, `liveDictationClassic.ts`, `chat-speech-input.js`, `form-voice-input.js`, `liveDictationProbe.ts`, `LiveDictationConnectionTest.tsx`, `admin_live_dictation_test.js`, deployers, `test_live_dictation_streaming.py`, `test_v2_live_dictation_logic.mjs`, `LIVE_DICTATION.md`)

### **(v1.0.298)**

#### Bug Fixes

*   **Dependabot Updates Brought Into Development**
    *   The browser assets check, the functional test suite and the staging UI smoke test now pin `actions/setup-node` v7.2.0, replacing v7.1.0.
    *   The weekly model catalog review is now compiled with gh-aw v1.4.8, replacing v1.2.2. That moves it to `github/gh-aw-actions/setup` v1.4.8 and `actions/setup-node` v7.2.0, and the compile check in CI pins the same compiler. The new compiler gives the workflow's setup and wrap-up jobs an OIDC token permission; the agent's own job does not get one.
    *   The catalog review sets `model-routing: false`, so it keeps the model it used before instead of the new compiler's default of routing to cheaper models.
    *   `filelock` 4.3.0, the other open Dependabot update, was already in Development.
    *   (Ref: `browser-assets-check.yml`, `functional-test-suite.yml`, `staging-ui-smoke.yml`, `refresh-model-catalog.md`, `refresh-model-catalog.lock.yml`, `actions-lock.json`, `model-catalog-check.yml`)

### **(v1.0.297)**

#### New Features

*   **Replies Read Aloud Sentence by Sentence, With Read-Along**
    *   A reply is read a sentence at a time: speech starts as soon as the first sentence is ready and the rest follow without gaps. Headings, list markers, link addresses, table pipes and code are cleaned up before reading.
    *   The sentence being read is highlighted, in amber while paused. Select any sentence to jump there.
    *   Read aloud on a reply becomes a small control while it reads: Pause or Resume, Stop, and an **HD** (green) or **SD** (amber) label. Select the label to switch quality from the current sentence.
    *   (Ref: `speechText.ts`, `speechPlayback.ts`, `useReadAlong.ts`, `SpeechCapsule.tsx`, `MessageActions.tsx`, `ReadAloudButton.tsx`, `SPOKEN_REPLIES_READ_ALONG.md`)

*   **Voice Options Beside the Microphone, in Chat and Ask AI**
    *   A speaker beside the microphone shows whether replies are read automatically and opens **Read replies aloud**, quality (Natural or Faster), speed, and the current voice, without going to Settings.
    *   **Settings > Spoken replies** adds **Quality**. HD uses the voice's most natural version; SD starts sooner. A voice without an HD version is read in SD and shows **SD**.
    *   `/api/chat/tts` accepts `quality` and names the voice and quality it used in `X-TTS-Voice` and `X-TTS-Quality`; the new `ttsQuality` preference accepts `hd` or `sd`.
    *   (Ref: `VoiceReplyControl.tsx`, `Composer.tsx`, `AssistThread.tsx`, `VoiceAudioCards.tsx`, `route_backend_tts.py`, `route_backend_users.py`, `userSettings.ts`, `listen-to-replies.md`)

#### Bug Fixes

*   **Replies Are Read Automatically However They Arrive**
    *   With automatic reading on, a reply that reached the screen more than about a second and a half after it finished, such as an orchestrated answer, was not read. Automatic reading now waits up to 30 seconds for the reply and stops waiting if you open another conversation.
    *   Audio is unlocked on your next click or key press, so a reply that finishes long after you sent the question is not held back by the browser.
    *   (Ref: `speechPlayback.ts`, `useNotificationRuntime.ts`, `test_v2_voice_replies_logic.mjs`, `test_v2_voice_replies.py`)

### **(v1.0.296)**

#### New Features

*   **A Workflow Run, Step by Step**
    *   A workflow's **Runs** tab draws the latest run on the workflow as it ran, the way the task builder draws it. Each box says what its step did: done, running (with the item a For each is on), waiting for your approval, delivered with points to confirm, skipped and why, stopped with its error, or not reached. A decision says which path it took.
    *   Beside the drawing the same steps are told in order in plain words, under a headline such as **Stopped at "Summarize evidence"**. Pick another run in **Recent runs** to draw that one. A run is drawn as it ran even after the workflow changes, and the view says when it has.
    *   Each step has **Technical details** (its exact execution or task item). The run row's old panel is now **Technical details for this run**, collapsed under the view.
    *   The task builder has a **Last run** switch beside **Edit** once a saved workflow has run.
    *   A new read-only route, `GET /api/{user|group}/workflows/<id>/runs/<run>/steps`, sums the run up per step through the run history's own access checks.
    *   Every runtime state has a name, so a step that ended invalid or incomplete shows as stopped, and a step waiting on its output says so. A plain run that stopped early draws the rest of its tasks as not reached.
    *   A running workflow is read again a few seconds after each read finishes (every 30 seconds while it waits on a person), and an unchanged run costs one read. On a 100-item For each with five steps, a read went from 15,392 point reads to 9,827 the first time, 6 after that, and 3 when nothing changed.
    *   (Ref: `functions_workflow_run_steps.py`, `functions_workflow_execution_history.py`, `functions_workflow_journal.py`, `route_backend_workflows.py`, `workflowRunSteps.ts`, `WorkflowRunView.tsx`, `WorkflowRunHistory.tsx`, `WorkflowTaskBuilder.tsx`, `WORKFLOW_RUN_VIEW.md`)

### **(v1.0.295)**

#### Bug Fixes

*   **The Plan Validator and the Capability Registry No Longer Import the Workflow Steps**
    *   The plan validator imported the four workflow step preparers from the modules that run those steps, and those modules import the validator. The executor, the planner and the plan editor now pass the preparers in one required object.
    *   The capability registry imported the workflow planning context for its four workflow availability checks. The checks moved to a module below the registry, with the allowlist pieces they read.
    *   Plans are checked, refused and run as before. The import layering guard's allow-list goes from 58 to 52 links.
    *   (Ref: `functions_orchestration_schema.py`, `functions_orchestration_step_preparers.py`, `functions_orchestration_workflow_availability.py`, `import_layers.json`, `test_orchestration_validator_layering.py`, `IMPORT_LAYERING_ORCHESTRATION_VALIDATOR_FIX.md`)

### **(v1.0.294)**

#### New Features

*   **Choose Who Can Use Microsoft 365**
    *   Admins can now turn Microsoft 365 sources on and still choose who uses them. **Require M365User App Role**, under Enterprise Connections > Microsoft 365 in Admin Settings, narrows Microsoft 365 to holders of the `M365User` app role. You can roll it out to part of a deployment by assigning the role to an Entra group.
    *   People without the role see no Microsoft 365 sources in Profile, chat, agents, orchestration or workflows. They also can't connect an account or save a Microsoft 365 action, and SimpleChat issues no Microsoft 365 sign-in token for them. Profile tells them that their administrator hasn't given them access.
    *   People without the role also can't start a workflow that uses Microsoft 365: Run now, resuming it, starting it from chat, accepting a workflow hand-off or running it through the inbound MCP server. This includes durable and group workflows. An MCP token that carries no app roles can't run such a workflow while the requirement is on.
    *   Turning the requirement on doesn't revoke Run as approvals already given. Those owners' scheduled workflows keep running until the approval is revoked. The Enterprise Connections pane still shows every source to administrators.
    *   New deployments get the role from the app registration manifest. For an existing deployment, add `M365User` to the app registration's roles before turning the requirement on.
    *   (Ref: `functions_m365_enterprise.py`, `functions_m365_connections.py`, `functions_workflow_runner.py`, `functions_m365_runtime.py`, `route_backend_workflows.py`, `functions_orchestration_workflow_runs.py`, `functions_mcp_server_tools.py`, `functions_settings.py`, `admin_app_roles.py`, `appRegistrationRoles.json`, `test_m365_user_app_role.py`, `M365_USER_APP_ROLE.md`)
