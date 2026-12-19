# document_owners.py
"""Run functions_documents definitions, and those that moved below it, from their own source.

Version: 1.0.393
Implemented in: 1.0.393

Import layering part C moved the revision-family helpers to ``functions_document_revisions`` and the
tag filters to ``functions_document_tag_filters``. Harnesses that compile document definitions from
source by name, and replace ``functions_documents`` with a stub built from them, use these helpers so
each name is read from the module that defines it, and the application modules that now import those
names from the lower modules receive the same definitions.
"""

from test_support.agent_delegation import execute_functions, module_stub
from test_support.app_source import defined_names


DOCUMENT_OWNER_FILES = (
    "functions_document_revisions.py",
    "functions_document_tag_filters.py",
    "functions_documents.py",
)
LOWER_DOCUMENT_MODULES = ("functions_document_revisions", "functions_document_tag_filters")


def execute_document_functions(names, namespace):
    """Execute each named function from whichever document owner module defines it."""
    names = set(names)
    found = set()
    for file_name in DOCUMENT_OWNER_FILES:
        chosen = names & defined_names(file_name)
        if chosen:
            execute_functions(file_name, chosen, namespace)
            found |= chosen
    assert found == names, f"Missing executable definitions: {names - found}"
    return namespace


def lower_document_module_stubs(namespace):
    """Stubs for the modules below functions_documents, each with the names it defines that namespace holds."""
    return {
        module_name: module_stub(module_name, **{
            name: namespace[name] for name in defined_names(f"{module_name}.py") if name in namespace
        })
        for module_name in LOWER_DOCUMENT_MODULES
    }
