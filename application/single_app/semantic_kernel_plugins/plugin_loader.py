# plugin_loader.py
"""Discover installed plugins without duplicating their runtime class identities."""

import importlib
import inspect
import logging
import os
import re
from typing import Any, Dict, Type, List

from functions_appinsights import log_event
from functions_published_files import GENERATED_FILE_KEY, PUBLISHED_FILES_KEY, published_files
from semantic_kernel_plugins.base_plugin import BasePlugin, declared_publisher


PLUGIN_DIR = os.path.dirname(__file__)
_TYPE_NAME = re.compile(r"[a-z0-9_]+")


def discover_plugins() -> Dict[str, Type[BasePlugin]]:
    """
    Dynamically discover all BasePlugin subclasses in the semantic_kernel_plugins directory.
    Returns a dict of {plugin_name: plugin_class}.
    Gracefully handles import errors for individual plugins.
    """
    plugins = {}
    for filename in os.listdir(PLUGIN_DIR):
        if filename.endswith('.py') and not filename.startswith('__') and filename != 'base_plugin.py' and filename != 'plugin_loader.py':
            module_name = filename[:-3]

            try:
                # Runtime guards and other loaders must see the same imported classes.
                module = importlib.import_module(f"semantic_kernel_plugins.{module_name}")

                for name, obj in inspect.getmembers(module, inspect.isclass):
                    if issubclass(obj, BasePlugin) and obj is not BasePlugin:
                        plugins[name] = obj

            except Exception as exc:
                log_event(
                    "[PLUGIN_LOADER] Plugin module could not be loaded.",
                    level=logging.WARNING,
                    extra={"plugin_name": module_name, "error_type": type(exc).__name__},
                )
                continue

    return plugins


def action_file_formats(manifest: Dict[str, Any]) -> List[str]:
    """The file formats a stored action can save, as its plugin declares them (from 1.0.478).

    The plugin of type ``example`` is in ``example_plugin.py``. A type without such a module, and one that
    cannot be loaded here, saves none. No plugin is created and nothing is called outside the process.
    """
    declared = manifest.get("type") if isinstance(manifest, dict) else None
    module_name = f"{declared.strip().lower()}_plugin" if isinstance(declared, str) else ""
    if not _TYPE_NAME.fullmatch(module_name) or not os.path.isfile(os.path.join(PLUGIN_DIR, f"{module_name}.py")):
        return []
    try:
        module = importlib.import_module(f"semantic_kernel_plugins.{module_name}")
        offered = [
            formats
            for _, plugin_class in inspect.getmembers(module, inspect.isclass)
            if issubclass(plugin_class, BasePlugin) and plugin_class.__module__ == module.__name__
            for formats in plugin_class.file_formats_for(manifest).values()
        ]
    except Exception as exc:
        log_event(
            "[PLUGIN_LOADER] The file formats of an action type could not be read.",
            level=logging.WARNING,
            extra={"plugin_name": module_name, "error_type": type(exc).__name__},
        )
        return []
    return list(dict.fromkeys(file_format for formats in offered for file_format in formats))


def files_from_citations(citations, conversation_id):
    """The files a direct chat's or a workflow agent's calls saved, from the calls' own results."""
    found = []
    for citation in citations or ():
        result = citation.get('function_result') if isinstance(citation, dict) else None
        if (
            isinstance(result, dict) and citation.get('success') is not False
            and declared_publisher(citation.get('plugin_name'), citation.get('function_name'))
        ):
            found.append({PUBLISHED_FILES_KEY: [result.get(GENERATED_FILE_KEY)]})
    return published_files(found, conversation_id)


def get_all_plugin_metadata() -> List[dict]:
    """
    Instantiate each discovered plugin and return a list of their metadata dicts.
    """
    plugins = discover_plugins()
    metadata_list = []
    for plugin_class in plugins.values():
        try:
            plugin_instance = plugin_class()
            metadata_list.append(plugin_instance.metadata)
        except Exception as e:
            continue
    return metadata_list
