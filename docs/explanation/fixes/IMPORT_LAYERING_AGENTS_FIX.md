# Import Layering: Agents and Plugins Fix

**Version: 1.0.267**

Fixed in version: **1.0.267**, recorded in `application/single_app/config.py`.

## Issue

The agent runtimes and two plugins imported modules that import them back. Eight such links were on
the import layering guard's allow-list (`functional_tests/import_layers.json`):

| Importer | Imported | What closed the cycle |
|---|---|---|
| `foundry_agent_runtime` | `functions_documents`, `functions_search_service`, `functions_simplechat_operations`, `functions_orchestration_external_configuration` | the model endpoint runtime, which all four reach, imported `resolve_authority` from the Foundry runtime |
| `agent_delegation_runtime` | `semantic_kernel_loader` | the loader builds the logging agent, which imported its usage tracking from the delegation runtime |
| `functions_action_recovery` | `semantic_kernel_loader` | the loader applies the recovery decision of a chat request |
| `semantic_kernel_plugins.agent_plugin` | `agent_delegation_runtime` | the delegation runtime uses the operation journal, which imported the plugin to recognise it |
| `semantic_kernel_plugins.mcp_plugin` | `semantic_kernel_plugins.mcp_plugin_factory` | the factory builds the plugin, and the plugin called its tools through the factory |

## Root cause

In each pair, one small piece that both sides need lived in the upper module.

## Technical details

This is stage 5 of the import layering plan. Every link is removed by moving that piece down.

| New module | Holds | Band |
|---|---|---|
| `functions_foundry_authority` | `resolve_authority`, a pure function | base |
| `agent_usage_tracking` | the usage record of one agent attempt, and the tracking of legacy group chat members | services |
| `functions_action_recovery_decision` | applying a chat request's one-shot recovery decision, with its fingerprints | services |
| `functions_mcp_connector` | `McpConnector`: discovery, probes and tool calls of an MCP action | services |

`agent_usage_attempt` writes its record through a new helper, `_record_agent_run`, called from the same
`finally` block with the same values. CodeQL read a lambda inside that block as a `return`.

`McpPluginFactory` is now a `McpConnector` that adds `create_from_config`, so its callers are
unchanged. The plugin calls its tools through `McpConnector`.

The operation journal lets a call pause for credentials when its plugin only reads, or keeps its
completed work in the credential journal. It recognised the Yamcs and agent plugins by importing
both. `action_credential_contracts` now has a class without behaviour, `SafeCredentialPause`, which
those two plugins carry and the journal checks.

### Behaviour

Unchanged. The moved definitions run with the same arguments, checks, errors and log events.

### Guards

`test_agent_plugin_layering.py` (new) checks that each moved definition has one copy, that only the
Yamcs and agent plugins carry `SafeCredentialPause`, and that the MCP factory adds nothing but
`create_from_config` to the connector.

### Files modified

- New: the four modules above.
- `agent_delegation_runtime.py`, `foundry_agent_runtime.py`, `functions_action_recovery.py`,
  `semantic_kernel_plugins/mcp_plugin_factory.py`: the definitions are replaced by imports.
- `agent_logging_chat_completion.py`, `functions_model_endpoint_runtime.py`,
  `semantic_kernel_loader.py`, `route_backend_chats.py`, `semantic_kernel_plugins/mcp_plugin.py`:
  import the new modules.
- `action_credential_contracts.py`, `functions_orchestration_operations.py`,
  `semantic_kernel_plugins/agent_plugin.py`, `semantic_kernel_plugins/yamcs_plugin.py`: the mark.
- `functional_tests/import_layers.json`: four new modules, eight links removed.
- Existing tests that load or patch the moved definitions use their new place. Assertions about
  behaviour are unchanged.

## Validation

- `test_import_layering.py`: 90 allow-listed links, none added.
- `test_agent_plugin_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- The moved definitions were compared with the previous version by syntax tree and are the same,
  except `agent_usage_attempt`: the body of its `finally` block is now the helper `_record_agent_run`.
