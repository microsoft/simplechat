from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional
import re
import inspect

class BasePlugin(ABC):
    # The functions of this plugin that change nothing outside the conversation (from 1.0.259).
    # An orchestration action step fails when a call that can write was not done, so a plugin
    # names its reads here. A function is listed only after it has been read and found to send,
    # create, change or delete nothing; one that is not listed is treated as able to write.
    READ_ONLY_FUNCTIONS = frozenset()
    # The functions of this plugin that save a file in the conversation, and each one's formats (from
    # 1.0.478): ``{"create_geojson_file": ("geojson",)}``. An orchestrated step lets no other function
    # save one. This is the only place it is said: the action catalog, the plan rules and the list of an
    # answer's files all read it from the class.
    PUBLISHED_FILE_FORMATS: Dict[str, Any] = {}

    @classmethod
    def file_formats_for(cls, manifest: Dict[str, Any]) -> Dict[str, Any]:
        """The declared file functions an action saved with this manifest offers.

        Overridden where that depends on the action's configuration. Reads the manifest and nothing else.
        """
        return cls.PUBLISHED_FILE_FORMATS

    def call_only_reads(self, function_name: str, arguments: Optional[Dict[str, Any]] = None) -> bool:
        """Whether a call of this function with these arguments can only read.

        Overridden where the answer depends on the action's configuration or on the arguments.
        """
        return function_name in self.READ_ONLY_FUNCTIONS

    def call_parameters(self, function_name: str, arguments: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """The parameters one call takes, as the action's stored definition states them (from 1.0.269).

        ``{name: {"required": bool, "schema": JSON schema}}``, for a function that the kernel shows as
        taking any arguments. None when the definition does not say: nothing is then claimed required.
        """
        return None

    def missing_parameters(self, function_name: str, arguments: Optional[Dict[str, Any]] = None) -> List[str]:
        """The required parameters this call does not give, by the names the definition uses."""
        given = {name for name, value in (arguments or {}).items() if value is not None}
        return [
            name for name, parameter in (self.call_parameters(function_name, arguments) or {}).items()
            if parameter["required"] and name not in given
        ]

    @property
    @abstractmethod
    def metadata(self) -> Dict[str, Any]:
        """
        Returns plugin metadata in a standard schema:
        {
            "name": str,
            "type": str,  # e.g., "function", "tool", "agent"
            "description": str,
            "methods": [
                {
                    "name": str,
                    "description": str,
                    "parameters": [
                        {"name": str, "type": str, "description": str, "required": bool}
                    ],
                    "returns": {"type": str, "description": str}
                }
            ]
        }
        """
        pass
    
    @property
    def display_name(self) -> str:
        """
        Returns the human-readable display name for this plugin.
        Override this method to provide a custom display name.
        Default implementation formats the class name.
        """
        class_name = self.__class__.__name__
        # Remove 'Plugin' suffix and format nicely
        name = class_name.replace('Plugin', '')
        
        # Split on word boundaries while preserving acronyms
        parts = re.findall(r'[A-Z]+(?=[A-Z][a-z]|$)|[A-Z][a-z]*', name)
        
        # Join with spaces and handle underscores
        formatted = ' '.join(parts).replace('_', ' ').strip()
        return formatted if formatted else name
    
    """
    This class provides common functionality and enforces a standard interface.
    All plugins should inherit from this base class.
    All plugins should call super().__init__(manifest) in their init constructor.
    """
    @abstractmethod
    def __init__(self, manifest: Optional[Dict[str, Any]] = None):
        self.manifest = manifest or {}
        self._enable_logging = True  # Enable plugin invocation logging by default

    def enable_invocation_logging(self, enabled: bool = True):
        """Enable or disable plugin invocation logging for this plugin."""
        self._enable_logging = enabled

    def is_logging_enabled(self) -> bool:
        """Check if plugin invocation logging is enabled."""
        return getattr(self, '_enable_logging', True)

    def get_functions(self) -> List[str]:
        """
        Returns a list of function names this plugin exposes for registration with SK.
        Default implementation returns an empty list.
        Override this method if you want to explicitly declare exposed functions.
        """
        functions = []
        # First check unbound functions on the class where decorator attributes are set
        for name, fn in inspect.getmembers(self.__class__, predicate=inspect.isfunction):
            if getattr(fn, "is_kernel_function", False):
                functions.append(name)

        # Fallback: check bound methods on the instance (older decorators may attach to the bound method)
        if not functions:
            for name, method in inspect.getmembers(self, predicate=inspect.ismethod):
                if getattr(method, "is_kernel_function", False):
                    functions.append(name)

        # Debug print for visibility during registration
        for f in functions:
            print(f"Registering function: {f}")

        return functions

    def _collect_kernel_methods_for_metadata(self) -> List[Dict[str, str]]:
        """
        Collect methods decorated with @kernel_function by parsing the class source code.
        Falls back to gathering function names and the first line of their docstring when decorator metadata isn't available.
        """
        methods: List[Dict[str, str]] = []
        try:
            src = inspect.getsource(self.__class__)
        except Exception:
            src = None
        if src:
            # Try to find @kernel_function(...description="...") followed by the def
            regex = re.compile(r"@kernel_function\s*\(\s*[^)]*?description\s*=\s*(['\"])(.*?)\1[^)]*?\)\s*(?:\n\s*@[^\"]*?)*\n\s*def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.S)
            for m in regex.finditer(src):
                desc = m.group(2).strip()
                name = m.group(3).strip()
                methods.append({"name": name, "description": desc})
        # If parsing didn't find anything, fall back to introspection of methods and docstrings
        if not methods:
            for name, fn in inspect.getmembers(self.__class__, predicate=inspect.isfunction):
                # skip private/internal functions
                if name.startswith("_"):
                    continue
                doc = (fn.__doc__ or "").strip().splitlines()
                desc = doc[0] if doc else ""
                methods.append({"name": name, "description": desc})
        return methods


def declared_publisher(class_name, function_name) -> bool:
    """Whether the loaded plugin class of this name declares that this function saves files (from 1.0.478).

    For the record of a call that ran, so its class is loaded.
    """
    classes = [BasePlugin]
    while classes:
        for found in classes.pop().__subclasses__():
            if found.__name__ == class_name and function_name in found.PUBLISHED_FILE_FORMATS:
                return True
            classes.append(found)
    return False
