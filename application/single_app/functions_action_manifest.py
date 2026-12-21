# functions_action_manifest.py
"""Dependency-free action type, origin, and retired-transport contracts."""

from copy import deepcopy
from dataclasses import dataclass
import re


MCP_STDIO_REMOVED_CODE = "mcp_stdio_removed"
MCP_STDIO_REMOVED_MESSAGE = (
    "This action uses stdio, which is no longer supported. "
    "Reconfigure it to use a supported remote MCP server, or delete it."
)
MCP_TYPE_ALIASES = frozenset({
    "mcp", "mcpplugin", "modelcontextprotocol", "modelcontextprotocolplugin",
})


class McpConfigurationError(ValueError):
    """An invalid MCP configuration with a stable, safe public message."""

    def __init__(self, message="MCP configuration is invalid.", code="validation"):
        super().__init__(message)
        self.public_message = message
        self.code = code


class McpStdioRemovedError(McpConfigurationError):
    """A retired configuration must never reach an executable connector."""

    def __init__(self):
        super().__init__(MCP_STDIO_REMOVED_MESSAGE, MCP_STDIO_REMOVED_CODE)


class SettingError(str):
    """A validation message that also says which settings it is about, by path, never by value."""

    def __new__(cls, message, *settings):
        error = super().__new__(cls, message)
        error.settings = settings
        return error


class ActionSettingValidation(ValueError):
    """A configuration was refused; ``settings`` holds the paths of the settings to correct.

    The message may repeat what the author entered. Only ``settings`` is for a response or a log.
    """

    def __init__(self, message, settings=()):
        super().__init__(message)
        self.settings = tuple(dict.fromkeys(settings))

    @classmethod
    def from_errors(cls, errors, default_message):
        """One refusal for a validator's messages; a plain message names no setting."""
        return cls('; '.join(errors) or default_message, [
            setting for error in errors for setting in getattr(error, 'settings', ())
        ])


def resolve_action_type(manifest):
    """Resolve supported MCP aliases without collapsing other runtime types."""
    if not isinstance(manifest, dict):
        raise ValueError("Action configuration must be an object.")
    declared_type = manifest.get("type")
    if declared_type is None or (isinstance(declared_type, str) and not declared_type.strip()):
        metadata = manifest.get("metadata")
        declared_type = metadata.get("type", "") if isinstance(metadata, dict) else ""
    if not isinstance(declared_type, str):
        raise ValueError("Action type must be a string.")
    declared_type = declared_type.strip()
    compact_type = re.sub(r"[\s_-]", "", declared_type).lower()
    return "mcp" if compact_type in MCP_TYPE_ALIASES else declared_type


def is_mcp_action(manifest):
    """Return whether the effective runtime action is MCP."""
    return resolve_action_type(manifest) == "mcp"


# Action types whose every function only reads (from 0.261.553). A step of one may be run
# again without the person's confirmation, because running it twice changes nothing outside
# the conversation. A type is listed only after its plugin has been read and found to have
# no function that sends, creates, changes or deletes anything; a type that is not listed is
# treated as able to act. A type is compared with spaces, underscores and hyphens removed.
# Listed so far:
# - yamcs: lists, describes and reads telemetry; its one SQL function refuses any statement
#   that is not a read (``YamcsPlugin._validate_read_only_statement``).
# - document_search, with every alias ``is_document_search_action`` accepts (from 1.0.98):
#   ``DocumentSearchPlugin``'s four functions, ``search_documents``,
#   ``retrieve_document_chunks``, ``get_document_accessibility_report`` and
#   ``summarize_document``, read the person's accessible documents and their stored chunks,
#   and the summary calls a model over them. None saves, sends, changes or deletes a document,
#   a record or a message. The one write any of them can cause is the accessibility report
#   rebuilding a missing derived Excel inventory, from the workbook's own bytes, into the
#   private content-screening container: a cache of what the workbook already holds that
#   nothing the person sees reads differently. ``functional_tests/test_run19_provider_throttling.py``
#   fails if the plugin gains a function.
DOCUMENT_SEARCH_TYPE_ALIASES = frozenset({"documentsearch", "documentsearchplugin", "search"})
READ_ONLY_ACTION_TYPES = frozenset({"yamcs"}) | DOCUMENT_SEARCH_TYPE_ALIASES


def _compact_type(declared):
    return re.sub(r"[\s_-]", "", declared).lower()


# The HTTP methods that only read, by HTTP's own definition of a safe method.
READ_ONLY_HTTP_METHODS = frozenset({"get", "head"})


def _openapi_operations_only_read(action):
    """Whether every operation of a stored OpenAPI action's own specification is GET or HEAD.

    An operation is every object-valued key of a path, which is what ``OpenApiPlugin`` makes a
    function of, so a key this does not know counts as able to act. An operation the action
    does not enable counts too. A specification that is not stored with the action, or that
    holds no operation, says nothing, so the action is treated as able to act.
    """
    spec = action.get("openapi_spec_content")
    fields = action.get("additionalFields")
    if not spec and isinstance(fields, dict):
        spec = fields.get("openapi_spec_content")
    paths = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths, dict) or not all(isinstance(item, dict) for item in paths.values()):
        return False
    methods = [
        method for item in paths.values() for method, operation in item.items() if isinstance(operation, dict)
    ]
    return bool(methods) and all(
        isinstance(method, str) and method.lower() in READ_ONLY_HTTP_METHODS for method in methods
    )


def action_is_read_only(action):
    """Whether a stored action's functions only read.

    Read from the action's own stored record, never from a plan: a step's intent is what the
    planner wrote, and a plan could call a write a read. The type answers for a type whose
    plugin has been read; an OpenAPI action's functions are its specification's operations, so
    the specification answers for it (from 1.0.249).
    """
    try:
        declared = _compact_type(resolve_action_type(action))
    except (TypeError, ValueError):
        return False
    return declared in READ_ONLY_ACTION_TYPES or (
        declared == "openapi" and _openapi_operations_only_read(action)
    )


def is_document_search_action(manifest):
    """Only registered native Document Search types can bind workspace sources."""
    return _compact_type(resolve_action_type(manifest)) in DOCUMENT_SEARCH_TYPE_ALIASES


def is_retired_mcp_stdio(manifest):
    """Inspect historical records without running active-config normalization."""
    if not isinstance(manifest, dict):
        return False
    try:
        if not is_mcp_action(manifest):
            return False
    except ValueError:
        return False
    fields = manifest.get("additionalFields")
    transport = fields.get("transport", "") if isinstance(fields, dict) else ""
    return (
        str(transport or "").strip().lower() == "stdio"
        or str(manifest.get("endpoint") or "").strip().lower().startswith("stdio:")
    )


def get_action_execution_status(manifest):
    """Derive management information; never use it as execution authority."""
    if is_retired_mcp_stdio(manifest):
        return {
            "state": "unsupported",
            "code": MCP_STDIO_REMOVED_CODE,
            "message": MCP_STDIO_REMOVED_MESSAGE,
        }
    return None


@dataclass(frozen=True)
class McpActionOrigin:
    """Authoritative origin established by a server-side authorized lookup."""

    scope_type: str
    scope_id: str
    action_id: str = ""

    def __post_init__(self):
        if self.scope_type not in {"personal", "group", "global"}:
            raise ValueError("Action origin has an unsupported scope.")
        if not isinstance(self.scope_id, str) or not self.scope_id.strip():
            raise ValueError("Action origin requires a scope identifier.")
        if self.scope_type == "global" and self.scope_id != "global":
            raise ValueError("Global action origin requires the global scope.")
        if not isinstance(self.action_id, str):
            raise ValueError("Action origin has an invalid action identifier.")


class ScopedActionManifest(dict):
    """Compare JSON payloads, keeping server-only authorization origin separate."""

    def __init__(self, manifest, origin):
        if not isinstance(origin, McpActionOrigin):
            raise ValueError("Action origin is required.")
        super().__init__(manifest)
        self._action_origin = origin

    def __eq__(self, other):
        return dict.__eq__(self, other)

    def __ne__(self, other):
        return dict.__ne__(self, other)

    @property
    def action_origin(self):
        return self._action_origin

    def copy(self):
        return ScopedActionManifest(self, self._action_origin)


def get_action_origin(manifest):
    """Never interpret dictionary keys as proof of a trusted origin."""
    return manifest.action_origin if isinstance(manifest, ScopedActionManifest) else None


def copy_action_manifest(manifest):
    """Copy an internal manifest without discarding its lookup provenance."""
    return deepcopy(manifest)


def bind_action_origin(manifest, scope_type, scope_id):
    """Bind a record to the collection/partition used by its authorized caller."""
    origin = McpActionOrigin(
        scope_type=scope_type,
        scope_id=str(scope_id or ""),
        action_id=str(manifest.get("id") or ""),
    )
    bound = ScopedActionManifest(deepcopy(dict(manifest)), origin)
    bound["type"] = resolve_action_type(bound)
    for field in ("runtime_user_id", "action_origin", "_action_origin", "execution_status"):
        bound.pop(field, None)
    bound["scope"] = "user" if scope_type == "personal" else scope_type
    bound["scope_id"] = origin.scope_id
    bound["is_global"] = scope_type == "global"
    bound["is_group"] = scope_type == "group"
    if scope_type == "personal":
        bound["user_id"] = origin.scope_id
        bound.pop("group_id", None)
    elif scope_type == "group":
        bound["group_id"] = origin.scope_id
        bound.pop("user_id", None)
    else:
        bound.pop("user_id", None)
        bound.pop("group_id", None)
    return bound
