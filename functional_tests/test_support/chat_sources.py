# chat_sources.py
"""The chat route and the modules split out of it, read as one source.

Version: 1.0.251
Implemented in: 1.0.251

Chat functions that services also use moved from ``route_backend_chats`` into the modules
listed here (import layering, stage 4). A test that selects chat definitions by name, or
checks how chat code is written, reads ``CHAT_SOURCES`` and does not depend on which of
these files holds a definition. ``test_route_layering.py`` proves each name has one
definition across them.

``CHAT_SOURCES`` has the parts of ``pathlib.Path`` such tests use: ``read_text``, ``open``
and ``name``. It is not a file, so the built-in ``open`` refuses it.
"""

import ast
import io
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parents[2] / "application" / "single_app"
# In the order they import each other, with the route last.
CHAT_SOURCE_FILES = (
    "functions_chat_values.py",
    "functions_agent_stream_retry.py",
    "functions_tabular_invocations.py",
    "functions_tabular_related_documents.py",
    "functions_tabular_generated_outputs.py",
    "functions_tabular_sk_analysis.py",
    "functions_mixed_source_tabular_evidence.py",
    "functions_chat_web_search.py",
    "functions_personal_conversation_access.py",
    "functions_chat_stream_registry.py",
    "functions_assigned_knowledge_context.py",
    "functions_chat_agent_selection.py",
    "route_backend_chats.py",
)
_MODULES = {file_name[:-3] for file_name in CHAT_SOURCE_FILES}


def _without_imports_of_each_other(source):
    """``source`` with the imports these files make of one another blanked out."""
    lines = source.splitlines(keepends=True)
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and node.module in _MODULES:
            for index in range(node.lineno - 1, node.end_lineno):
                lines[index] = "\n"
    return "".join(lines)


class ChatSources:
    """The text of every chat source file, in order."""

    name = "chat sources"

    def read_text(self, encoding="utf-8", errors=None):
        return "\n\n".join(
            _without_imports_of_each_other((APP_ROOT / file_name).read_text(encoding=encoding, errors=errors))
            for file_name in CHAT_SOURCE_FILES
        )

    def open(self, mode="r", encoding="utf-8", errors=None):
        assert mode == "r", "The chat sources are read only."
        return io.StringIO(self.read_text(encoding=encoding, errors=errors))

    def __str__(self):
        return self.name

    def __fspath__(self):
        return self.name


CHAT_SOURCES = ChatSources()
