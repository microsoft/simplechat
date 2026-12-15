# Import Layering: Routes Fix

**Version: 1.0.256**

Fixed in version: **1.0.256**, recorded in `application/single_app/config.py`.

## Issue

Services imported route modules from inside functions. Fourteen such links were on the import
layering guard's allow-list (`functional_tests/import_layers.json`):

| Importer | Route | What crossed |
|---|---|---|
| `functions_tabular_analysis` | `route_backend_chats` | the tabular analysis run, generated output, related documents and mixed-source evidence |
| `functions_native_analysis_results` | `route_backend_chats` | reading the result or the error of a tabular tool call |
| `functions_orchestration_adapters` | `route_backend_chats` | web search, one query or several |
| `functions_chat_content_review` | `route_backend_chats` | the registry of replies being streamed |
| `functions_action_credential_runtime`, `functions_action_recovery` | `route_backend_chats` | opening and authorizing a personal conversation, and choosing the chat agent |
| `agent_delegation_runtime` | `route_backend_chats` | the assigned knowledge context of an agent |
| `functions_workflow_runner` | `route_backend_chats` | the agent retry settings |
| `functions_orchestration_model_routing` | `route_frontend_chats` | the chat model catalog |
| `functions_control_center` | `route_backend_control_center` | the metrics of a user or a group |
| `functions_generated_artifact_sources`, `functions_orchestration_bootstrap` | `route_enhanced_citations` | the access check of a generated chat file |
| `functions_group_agent_access` | `route_backend_agents` | the model endpoints an agent editor offers |
| `functions_ui_pages` | `route_frontend_v2` | whether the V2 bundle is built |

One more was hidden from the guard: `functions_workflow_chat_delivery_worker` looked
`route_backend_chats` up in `sys.modules`.

## Root cause

`route_backend_chats.py` had grown to 33,422 lines. Orchestration, workflows and agents came to need
functions it held, and imported the route that registers the chat endpoints to get them.

## Technical details

This is stage 4 of the import layering plan.

### Move it down

Each new module holds definitions that moved as they were.

| New module | Holds | Band |
|---|---|---|
| `functions_chat_values` | bounded integers and shortened log text | base |
| `functions_agent_stream_retry` | applying and restoring an agent's retry settings | base |
| `functions_tabular_invocations` | reading tabular tool calls: results, errors, new calls, the source of a generated file | services |
| `functions_tabular_related_documents` | documents that tabular rows refer to | services |
| `functions_tabular_generated_outputs` | creating or queueing a file from tabular results | services |
| `functions_tabular_sk_analysis` | the tabular analysis run | services |
| `functions_mixed_source_tabular_evidence` | tabular evidence for a chat that also has documents | services |
| `functions_chat_web_search` | web search, and several searches for one question | services |
| `functions_chat_stream_registry` | the replies being streamed, their replay and status | services |
| `functions_personal_conversation_access` | creating and authorizing a personal conversation | services |
| `functions_assigned_knowledge_context` | an agent's assigned knowledge as chat context | services |
| `functions_chat_agent_selection` | the agent a chat request names, when the person may use it | services |
| `functions_control_center_metrics` | the metrics of a user or a group, and their cache | services |
| `functions_chat_artifact_access` | the access check of a generated chat file | services |
| `functions_agent_model_endpoints` | the model endpoints an agent editor offers | services |
| `functions_v2_bundle` | where the compiled V2 interface is, and whether it is built | base |

The routes import the names they use from these modules, so each name they still use is the same
object. `route_backend_chats.py` goes to 21,716 lines. It imports only the moved names it uses.

`functions_orchestration_model_routing` calls `build_chat_model_catalog` in
`functions_chat_model_catalog`, which the route's function only passed its arguments to.

### Move it between services

Without the route in between, four groups of functions would have closed cycles among services:

- `sanitize_generated_artifact_history` is now in `functions_generated_artifact_history`. It calls the
  access check of a chat file, which is built on `functions_generated_artifact_sources`.
- `retracted_stream_payload` is now in `functions_chat_checked_history`. The stream registry calls it,
  and the content review calls the registry.
- `get_new_plugin_invocations` is now in `functions_tabular_invocations`. The chat route's wrapper for
  it is gone.
- `direct_tabular_plan_queues_output` is now in `functions_tabular_orchestration`, and
  `queue_direct_tabular_generated_output_from_plan` in `functions_tabular_generated_outputs`.

`functions_tabular_analysis` still offers workflows the same functions and loads each when it is first
called, so importing it still loads neither `config` nor a route.

### Behaviour

Unchanged. The same functions run with the same arguments, checks, errors and log events. Two moved
functions read the tabular parity names with `globals().get(...)`, which finds only names of the module
the function is in. They now refer to those names directly, so a missing one is an error and not a
silently skipped event.

Four of the new modules (`functions_chat_artifact_access`, `functions_chat_stream_registry`,
`functions_control_center_metrics` and `functions_personal_conversation_access`) read their Cosmos
containers as `config.<name>` when they use them. `route_backend_chats.py` sets two of those names on
`config`, so a name imported once could hold an older object.

### Guards

`test_route_layering.py` (new) fails when a module below the routes band imports a route or holds a
route's module name as a string. It also checks that each moved definition has one copy.

### Files modified

- New: the seventeen modules above.
- The five routes and the service modules the definitions came from: the definitions are replaced by
  imports.
- The importers in the first table, `functions_workflow_chat_delivery_worker.py`,
  `content_screening/history.py`, `route_backend_action_credentials.py` and
  `route_backend_collaboration.py`: import the new modules.
- `functional_tests/import_layers.json`: seventeen new modules, fourteen links removed.
- `functional_tests/cosmos_response_boundaries.json`: the entries of the seven moved functions that read
  Cosmos follow them to their new files, and the module and import fingerprints are refreshed. No Cosmos
  read, query, write or response use changed.
- `functional_tests/test_support/log_event_built_messages_held.json`: the 29 log messages built from
  values that moved out of `route_backend_chats.py` are counted in their new files. The total is the same.
- `scripts/check_broken_access_control.py`: also checks `functions_personal_conversation_access.py`, so
  the moved conversation reads stay under the check. `_resolve_authorized_conversation_context` is the
  access check itself and says so in a `bac-check` comment.
- `scripts/benchmark_stream_replay.py`: finds the stream session code in either layout, so it still
  compares a version before this one with a later one.
- `functional_tests/test_support/chat_sources.py` (new): the chat route and its twelve modules as one
  source, for tests that select chat functions by name or read how chat code is written.
- Existing tests that load, patch or read the moved definitions use their new place. Assertions about
  behaviour are unchanged.

## Validation

- `test_import_layering.py`: 6 passed; 98 allow-listed links, none added.
- `test_route_layering.py`: 24 passed.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- `scripts/check_broken_access_control.py` and `scripts/check_xss_sinks.py` over the new modules: passed.
- The definitions of every modified module were compared with the previous version by syntax tree. None
  is missing, and only functions whose imports changed differ, apart from the parity names above.
- Every module-level name the moved functions read was compared, in a running process, with what it
  was before the move. Each refers to the same object.
