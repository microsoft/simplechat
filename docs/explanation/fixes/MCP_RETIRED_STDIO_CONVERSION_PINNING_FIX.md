# MCP Retired Stdio Conversion Pinning Fix

Fixed in version: **0.261.505**

Related version update: `application/single_app/config.py` advances `VERSION`
from `0.261.504` to `0.261.505`.

## Issue and root cause

A user could not convert a retired stdio MCP action into a remote MCP action
from the bulk personal action save, even after discovering the remote server's
tools and approving their fingerprints. The save failed with
`Discover and approve MCP tools before saving this action.`

The bulk save passes the legacy action it replaces to
`validate_mcp_tool_pinning_for_save()` as the existing action, so the check can
tell whether the connection changed. The check normalized the existing action's
MCP fields to compare them. For a stdio action, normalization raises
`McpStdioRemovedError`, because stdio is no longer supported. That error is a
`ValueError`, and the route reports every `ValueError` from the pinning check as
the discovery message. The approved fingerprints were never compared.

## Technical details

File modified: `application/single_app/functions_mcp_tool_pinning.py`.

`validate_mcp_tool_pinning_for_save()` now catches `McpStdioRemovedError` while
reading the existing action's connection and treats the retired action as having
no comparable connection. Converting it is a new remote connection, so it still
needs approved fingerprints that match the discovered tools:

- with no fingerprints, the save is refused with the discovery message, as before;
- with fingerprints that match the discovered tools and prompts, the save passes;
- with fingerprints that do not match, the save is refused with the mismatch message.

Remote actions are unaffected: their existing connection still normalizes and is
compared field by field.

## Validation

- `functional_tests/test_mcp_tool_fingerprint_pinning.py` adds
  `test_converting_a_retired_stdio_action_needs_approval_instead_of_failing`.
  It fails on the previous code and passes with the fix.
- `functional_tests/test_mcp_drift_cosmos_contract.py` still passes: the module's
  storage owner, `persist_mcp_tool_drift`, is unchanged, and its reviewed boundary
  in `functional_tests/cosmos_response_boundaries.json` is re-recorded for the new
  module digest.
- `functional_tests/test_user_plugin_bulk_save_id_preservation.py` stays on the
  known-failures list: its harness needs imports that change a reviewed Cosmos
  seam, which needs fault-injection evidence first.
- `functional_tests/test_mcp_legacy_stdio_management.py` passes in full.
