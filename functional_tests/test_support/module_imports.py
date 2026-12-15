# module_imports.py
"""Give selected application definitions the names their own module imports.

Version: 1.0.237
Implemented in: 0.261.511

A harness that copies a few functions out of an application file must also provide
every module-level name those functions read. ``load_module_imports`` runs the file's
own ``import x`` and ``from x import y`` statements, narrowed to the names the selected
code reads and the test has not already provided, so the harness follows the module's
imports instead of keeping its own copy of them. Names the test provides (stubs, fakes)
always win.
"""

import ast

from test_support.chat_sources import CHAT_SOURCES
from test_support.agent_delegation import application_source


def read_names(nodes):
    """Every name the given definitions read."""
    return {
        node.id for root in nodes for node in ast.walk(root)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }


def load_module_imports(file_name, nodes, namespace, *, assignments=False):
    """Run ``file_name``'s import statements for the names ``nodes`` read and ``namespace`` lacks.

    ``file_name`` is a file of the application, or ``chat_sources.CHAT_SOURCES``.
    With ``assignments``, module-level constants the definitions read are run too.
    Returns ``namespace``.
    """
    tree = ast.parse(application_source(file_name).read_text(encoding="utf-8-sig"))
    wanted = read_names(nodes) - set(namespace)
    body = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            aliases = [alias for alias in node.names if (alias.asname or alias.name.split(".")[0]) in wanted]
            if aliases:
                body.append(ast.Import(names=aliases))
        elif isinstance(node, ast.ImportFrom):
            aliases = [alias for alias in node.names if (alias.asname or alias.name) in wanted]
            if aliases:
                body.append(ast.ImportFrom(module=node.module, names=aliases, level=node.level))
        elif assignments and isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in wanted for target in node.targets
        ):
            body.append(node)
    module = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))
    exec(compile(module, file_name, "exec"), namespace)
    return namespace
