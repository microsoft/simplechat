# mcp_plugin.py
"""Semantic Kernel plugin descriptor for Model Context Protocol actions."""

from typing import Any, Dict, List, Optional
from functions_call_outcomes import failed_result

from semantic_kernel.functions import kernel_function
from semantic_kernel.functions.kernel_plugin import KernelPlugin

from functions_action_manifest import (
    McpActionOrigin,
    McpConfigurationError,
    McpStdioRemovedError,
    copy_action_manifest,
    get_action_origin,
    is_retired_mcp_stdio,
    resolve_action_type,
)
from functions_argument_refusal import argument_refusal
from functions_debug import debug_print
from functions_mcp_connector import McpConnector
from functions_mcp_operations import (
    MCP_PLUGIN_TYPE,
    McpRuntimeError,
    classify_mcp_exception,
    mcp_tool_argument_schema,
    normalize_mcp_additional_fields,
    normalize_mcp_tool_metadata,
    normalize_mcp_tool_call_arguments,
    validate_mcp_tool_arguments,
)
from functions_mcp_tool_pinning import (
    MCP_TOOL_FINGERPRINTS_FIELD,
    filter_pinned_mcp_tools,
    normalize_mcp_tool_fingerprints,
)
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import (
    plugin_function_logger,
    report_plugin_invocation_failure,
)


class McpPlugin(BasePlugin):
    """Model Context Protocol action descriptor.

    A call refused for its arguments (no tool name, a tool this action does not admit, or
    arguments that fail the tool's input schema) is answered as an argument refusal
    (``functions_argument_refusal``) that names the argument, the check's code and what is
    valid: the tools this action can call, or the tool's input schema (from 1.0.102). A tool
    with no usable schema is a configuration fault and keeps its validation error.
    """

    def __init__(
        self, manifest: Optional[Dict[str, Any]] = None, *, origin: Optional[McpActionOrigin] = None
    ):
        super().__init__(manifest)
        self.manifest = copy_action_manifest(manifest) if manifest is not None else {"type": MCP_PLUGIN_TYPE}
        self._origin = origin if origin is not None else get_action_origin(self.manifest)
        self._additional_fields = self._validate_manifest()
        self._metadata = self.manifest.get("metadata", {}) if isinstance(self.manifest.get("metadata"), dict) else {}
        self.manifest["type"] = MCP_PLUGIN_TYPE
        self.manifest["additionalFields"] = self._additional_fields
        self._allowed_tool_names = set(self._additional_fields.get("allowed_tool_names") or [])
        self._fingerprints = normalize_mcp_tool_fingerprints(
            self._additional_fields.get(MCP_TOOL_FINGERPRINTS_FIELD)
        )
        self._tools = self._filter_tools(self._approved_tools(
            normalize_mcp_tool_metadata(self._additional_fields.get("mcp_tools", []))
        ))

    READ_ONLY_FUNCTIONS = frozenset({"list_configured_tools"})

    def call_only_reads(self, function_name, arguments=None):
        """A tool only reads when its own definition says so (the MCP ``readOnlyHint`` annotation).

        The definition is the one the action was configured with, matched to its approved
        fingerprint. A tool that says nothing is treated as able to write, as MCP defines.
        """
        if function_name in self.READ_ONLY_FUNCTIONS:
            return True
        tools = self._called_tools(function_name, arguments)
        return bool(tools) and all(
            (tool.get("annotations") or {}).get("readOnlyHint") is True for tool in tools
        )

    def _called_tools(self, function_name, arguments=None):
        name, field = function_name, "function_name"
        if function_name == "call_tool":
            name, field = str((arguments or {}).get("tool_name") or "").strip(), "original_name"
        return [tool for tool in self._tools if name and tool.get(field) == name]

    def call_parameters(self, function_name, arguments=None):
        """The arguments a configured tool's own input schema states (from 1.0.269)."""
        tools = self._called_tools(function_name, arguments)
        schema = tools[0].get("input_schema") if len(tools) == 1 else None
        properties = schema.get("properties") if isinstance(schema, dict) else None
        if function_name == "call_tool" or not isinstance(properties, dict):
            # ``call_tool`` takes the tool's arguments inside one of its own; it checks them itself.
            return None
        return {
            name: {"required": name in (schema.get("required") or []), "schema": field}
            for name, field in properties.items() if isinstance(field, dict)
        }

    def _validate_manifest(self):
        if not isinstance(self.manifest, dict) or resolve_action_type(self.manifest) != MCP_PLUGIN_TYPE:
            raise McpConfigurationError("Only an MCP action can use an MCP connector.")
        if is_retired_mcp_stdio(self.manifest):
            raise McpStdioRemovedError()
        if self._origin is not None and not isinstance(self._origin, McpActionOrigin):
            raise PermissionError("MCP execution requires a trusted action origin.")
        return normalize_mcp_additional_fields(self.manifest.get("additionalFields", {}))

    def _filter_tools(self, tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not self._allowed_tool_names:
            return tools
        return [
            tool
            for tool in tools
            if tool.get("original_name") in self._allowed_tool_names
            or tool.get("function_name") in self._allowed_tool_names
        ]

    def _approved_tools(self, tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        approved_tools, drift = filter_pinned_mcp_tools(tools, self._fingerprints)
        if drift.get("has_drift"):
            debug_print(
                "[MCP_PLUGIN] Cached MCP tool metadata does not match approved fingerprints; "
                f"changed={drift.get('changed')} new={drift.get('new')} removed={drift.get('removed')}"
            )
        return approved_tools

    @property
    def display_name(self) -> str:
        return "Model Context Protocol"

    @property
    def metadata(self) -> Dict[str, Any]:
        methods = [
            {
                "name": "list_configured_tools",
                "description": "List MCP tools configured on this action manifest.",
                "parameters": [],
                "returns": {"type": "dict", "description": "Configured MCP tool metadata."},
            }
        ]

        for tool in self._tools:
            methods.append({
                "name": tool.get("function_name") or tool.get("original_name"),
                "description": tool.get("description") or "MCP tool discovered from the configured server.",
                "parameters": [],
                "returns": {"type": "object", "description": "MCP tool result."},
            })

        return {
            "name": self.manifest.get("name", "mcp"),
            "type": MCP_PLUGIN_TYPE,
            "description": self.manifest.get("description") or "Model Context Protocol action configuration.",
            "server_profile": self._additional_fields.get("server_profile"),
            "transport": self._additional_fields.get("transport"),
            "methods": methods,
        }

    def get_functions(self) -> List[str]:
        return ["list_configured_tools", "call_tool"] + [
            tool.get("function_name")
            for tool in self._tools
            if tool.get("function_name")
        ]

    def get_kernel_plugin(self, plugin_name: str = "mcp") -> KernelPlugin:
        """Create a KernelPlugin with dynamic MCP tool functions."""
        functions = {
            "list_configured_tools": self.list_configured_tools,
            "call_tool": self.call_tool,
        }

        for tool in self._tools:
            function_name = tool.get("function_name")
            original_name = tool.get("original_name")
            if not function_name or not original_name:
                continue
            functions[function_name] = self._create_tool_function(tool)

        return KernelPlugin.from_object(
            plugin_name,
            functions,
            description=self.metadata.get("description"),
        )

    def _create_tool_function(self, tool: Dict[str, Any]):
        original_name = tool.get("original_name")
        function_name = tool.get("function_name")
        description = tool.get("description") or f"Call MCP tool {original_name}."
        input_schema = tool.get("input_schema") if isinstance(tool.get("input_schema"), dict) else {}

        if input_schema:
            description = f"{description}\n\nInput schema: {input_schema}"

        async def tool_function(**kwargs):
            result = await self.call_tool(original_name, kwargs)
            return self._report_tool_outcome(result)

        tool_function.__name__ = function_name
        tool_function.__qualname__ = f"McpPlugin.{function_name}"
        wrapped_function = plugin_function_logger("McpPlugin")(tool_function)
        # The function is not a method, so it names the plugin whose definition says what it does.
        wrapped_function.simplechat_plugin = self
        return kernel_function(name=function_name, description=description)(wrapped_function)

    @plugin_function_logger("McpPlugin")
    @kernel_function(description="List the MCP tools configured on this action manifest.")
    def list_configured_tools(self) -> dict:
        """Return configured MCP tool metadata for this action."""
        return {
            "success": True,
            "transport": self._additional_fields.get("transport"),
            "allowed_tool_names": sorted(self._allowed_tool_names),
            "fingerprint_manifest_hash": self._fingerprints.get("manifest_hash"),
            "tool_count": len(self._tools),
            "tools": self._tools,
        }

    @plugin_function_logger("McpPlugin")
    @kernel_function(description="Call an MCP tool by its original MCP tool name with a JSON object of arguments.")
    async def call_tool(self, tool_name: str, arguments: Optional[dict] = None) -> dict:
        """Call a configured MCP tool by original name."""
        result = await self._call_tool(tool_name, arguments)
        return self._report_tool_outcome(result)

    @staticmethod
    def _report_tool_outcome(result: dict) -> dict:
        """Report a tool's own failure, and type it as a failed call for every route (1.0.410).

        MCP states a tool's failure as ``success: false`` (``McpConnector``); there is no
        not-found type in the protocol, so every failure is a failed call.
        """
        if result.get("success") is False:
            report_plugin_invocation_failure(result.get("error") or "MCP tool call failed.")
            if "outcome" not in result:
                return failed_result({"error_type": "tool_failed", **result})
        return result

    async def _call_tool(self, tool_name: str, arguments: Optional[dict] = None) -> dict:
        try:
            self._validate_manifest()
        except (ValueError, PermissionError) as exc:
            error_info = classify_mcp_exception(exc, "tool_call")
            return failed_result({
                "success": False,
                "error": error_info["message"],
                "error_type": error_info["category"],
                "retryable": False,
            })
        normalized_tool_name = str(tool_name or "").strip()
        configured_tool_names = {tool.get("original_name") for tool in self._tools}
        # The tools a call can name: the configured tools, or the allowed names when none are.
        callable_tool_names = sorted(name for name in (configured_tool_names or self._allowed_tool_names) if name)
        valid_tool_names = {"allowed_values": callable_tool_names} if callable_tool_names else {}
        if not normalized_tool_name:
            return argument_refusal(
                "tool_name is required", code="tool_name_required", argument="tool_name", **valid_tool_names,
            )

        if self._allowed_tool_names and normalized_tool_name not in self._allowed_tool_names and normalized_tool_name not in configured_tool_names:
            return argument_refusal(
                f"Tool '{normalized_tool_name}' is not allowed for this MCP action.",
                code="tool_not_allowed",
                argument="tool_name",
                **valid_tool_names,
                allowed_tools=sorted(self._allowed_tool_names),
            )
        if configured_tool_names and normalized_tool_name not in configured_tool_names:
            return argument_refusal(
                f"Tool '{normalized_tool_name}' is not configured for this MCP action.",
                code="tool_not_configured",
                argument="tool_name",
                **valid_tool_names,
                configured_tools=sorted(configured_tool_names),
            )
        configured_tool = next(
            (tool for tool in self._tools if tool.get("original_name") == normalized_tool_name),
            None,
        )
        normalized_arguments = normalize_mcp_tool_call_arguments(
            configured_tool,
            arguments if arguments is not None else {},
        )
        if self._additional_fields.get("validate_tool_arguments"):
            validation_errors = validate_mcp_tool_arguments(configured_tool, normalized_arguments)
            input_schema = mcp_tool_argument_schema(configured_tool)
            if validation_errors and input_schema is not None:
                return argument_refusal(
                    "MCP tool arguments failed input schema validation.",
                    code="arguments_failed_input_schema",
                    argument="arguments",
                    input_schema=input_schema,
                    validation_errors=validation_errors,
                )
            if validation_errors:
                return failed_result({
                    "success": False,
                    "error": "MCP tool arguments failed input schema validation.",
                    "error_type": "validation",
                    "validation_errors": validation_errors,
                })

        return await self.invoke_tool(normalized_tool_name, normalized_arguments or {})

    async def invoke_tool(self, tool_name: str, arguments: Optional[dict] = None) -> dict:
        """Invoke an MCP tool through the factory's native MCP connector."""
        try:
            debug_print(
                f"[MCP_PLUGIN] Invoking MCP tool tool_name={tool_name} "
                f"transport={self._additional_fields.get('transport')} "
                f"endpoint_present={bool(str(self.manifest.get('endpoint') or '').strip())} "
                f"argument_keys={sorted(arguments.keys()) if isinstance(arguments, dict) else []}"
            )
            result = await McpConnector.call_tool_from_config(
                self.manifest,
                tool_name,
                arguments or {},
                origin=self._origin,
            )
            debug_print(
                f"[MCP_PLUGIN] MCP tool completed tool_name={tool_name} "
                f"success={result.get('success') if isinstance(result, dict) else '<unknown>'}"
            )
            return result
        except Exception as exc:
            error_info = classify_mcp_exception(exc, "tool_call")
            category = exc.category if isinstance(exc, McpRuntimeError) else error_info["category"]
            debug_print(
                f"[MCP_PLUGIN] MCP tool call failed tool_name={tool_name} "
                f"exception_type={type(exc).__name__} category={error_info['category']}"
            )
            return failed_result({
                "success": False,
                "error": error_info["message"],
                "error_type": category,
                "operation": "tool_call",
                "details": error_info["message"],
                "retryable": False,
            })