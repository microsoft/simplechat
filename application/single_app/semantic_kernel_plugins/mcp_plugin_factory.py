# mcp_plugin_factory.py
"""Factory for creating Model Context Protocol Semantic Kernel plugins."""

from typing import Any, Dict, Optional

from functions_action_manifest import McpActionOrigin
from functions_mcp_connector import McpConnector
from semantic_kernel_plugins.mcp_plugin import McpPlugin


class McpPluginFactory(McpConnector):
    """Factory for MCP plugin instances from stored action manifests."""

    @classmethod
    def create_from_config(cls, config: Dict[str, Any], *, origin: Optional[McpActionOrigin] = None) -> McpPlugin:
        """Create an MCP plugin from an action manifest."""
        manifest = cls._normalize_manifest(config)
        return McpPlugin(manifest, origin=origin)
