# test_module_all_exports.py
#!/usr/bin/env python3
"""
Functional test for the explicit __all__ lists of star-imported modules.
Version: 1.0.217
Implemented in: 1.0.198 (config.py); extended in 1.0.206 to functions_authentication,
functions_settings, functions_documents and functions_logging; extended in 1.0.216 to
the twelve star-imported function modules (functions_activity_logging,
functions_appinsights, functions_approvals, functions_chat, functions_content,
functions_global_actions, functions_group, functions_notifications,
functions_personal_actions, functions_prompts, functions_public_workspaces,
functions_search); extended in 1.0.217 to the 42 route modules that app.py
star-imports.

This test ensures that each checked module's __all__ lists exactly the names other
modules take from it: every listed name is one the module defines on every path (so
`from X import *` cannot fail at startup), none is one of the module's own imports
(a module that uses logging, os or log_event imports it itself), every name another
module uses from it is listed, and every listed name has at least one such user.

It also ensures that no module loses a name it reached through a chain of star
imports: when module C star-imports B, and B star-imports A, C used to see A's names
through B. Once B has an __all__, it passes on only its own names, so C must import
anything else it uses directly.

The check is static (ast and symtable). It never imports the modules, which build
live Azure clients at import time, so it runs offline in CI.
"""

import ast
import builtins
import os
import symtable
import sys


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO_ROOT, 'application', 'single_app')
FUNCTIONAL_TESTS_DIR = os.path.join(REPO_ROOT, 'functional_tests')
CHECKED_MODULES = (
    'config',
    'functions_authentication',
    'functions_settings',
    'functions_documents',
    'functions_logging',
    'functions_activity_logging',
    'functions_appinsights',
    'functions_approvals',
    'functions_chat',
    'functions_content',
    'functions_global_actions',
    'functions_group',
    'functions_notifications',
    'functions_personal_actions',
    'functions_prompts',
    'functions_public_workspaces',
    'functions_search',
    'route_backend_chats',
    'route_backend_control_center',
    'route_backend_conversations',
    'route_backend_documents',
    'route_backend_feedback',
    'route_backend_group_actions_scoped',
    'route_backend_group_agents_scoped',
    'route_backend_group_documents',
    'route_backend_group_endpoints_scoped',
    'route_backend_group_file_sources_scoped',
    'route_backend_group_identities_scoped',
    'route_backend_group_prompts',
    'route_backend_group_prompts_scoped',
    'route_backend_groups',
    'route_backend_models',
    'route_backend_notifications',
    'route_backend_prompts',
    'route_backend_public_documents',
    'route_backend_public_prompts',
    'route_backend_public_workspaces',
    'route_backend_retention_policy',
    'route_backend_safety',
    'route_backend_search',
    'route_backend_settings',
    'route_backend_users',
    'route_backend_workflows',
    'route_external_health',
    'route_frontend_admin_settings',
    'route_frontend_agents',
    'route_frontend_authentication',
    'route_frontend_chats',
    'route_frontend_control_center',
    'route_frontend_conversations',
    'route_frontend_feedback',
    'route_frontend_group_workspaces',
    'route_frontend_groups',
    'route_frontend_notifications',
    'route_frontend_profile',
    'route_frontend_public_workspaces',
    'route_frontend_safety',
    'route_frontend_support',
    'route_frontend_workspace',
)
SKIPPED_DIRS = {'__pycache__', 'node_modules', 'static', 'templates', '.venv', 'venv'}
IMPLICIT_NAMES = set(dir(builtins)) | {
    '__file__', '__name__', '__doc__', '__package__', '__spec__', '__builtins__',
    '__path__', '__loader__', '__cached__', '__debug__', '__annotations__',
}


def read_file_text(file_path):
    with open(file_path, 'r', encoding='utf-8-sig') as file_handle:
        return file_handle.read()


# ---------------------------------------------------------------------------
# A checked module: what it binds, what it binds on every path, and its __all__
# ---------------------------------------------------------------------------

def _target_names(target):
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            yield from _target_names(element)
    elif isinstance(target, ast.Starred):
        yield from _target_names(target.value)


def _statement_bindings(node):
    """Names one simple statement binds, and whether they come from an import."""
    if isinstance(node, ast.Assign):
        return {name for target in node.targets for name in _target_names(target)}, False
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return set(_target_names(node.target)), False
    if isinstance(node, ast.AugAssign):
        return set(_target_names(node.target)), False
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}, False
    if isinstance(node, ast.Import):
        return {alias.asname or alias.name.split('.')[0] for alias in node.names}, True
    if isinstance(node, ast.ImportFrom):
        return {alias.asname or alias.name for alias in node.names if alias.name != '*'}, True
    return set(), False


def _ends_by_raising(body):
    return bool(body) and isinstance(body[-1], ast.Raise)


def _bound_on_every_path(body):
    """Names a block binds on every path that runs past its end.

    A branch that ends with `raise` never runs past the block, so it does not
    limit what the other branches bind.
    """
    bound = set()
    for node in body:
        names, _ = _statement_bindings(node)
        bound |= names
        if isinstance(node, ast.If):
            branches = [branch for branch in (node.body, node.orelse) if not _ends_by_raising(branch)]
            if branches:
                common = _bound_on_every_path(branches[0])
                for branch in branches[1:]:
                    common &= _bound_on_every_path(branch)
                bound |= common
        elif isinstance(node, ast.Try):
            completed = _bound_on_every_path(node.body) | _bound_on_every_path(node.orelse)
            for handler in node.handlers:
                if not _ends_by_raising(handler.body):
                    completed &= _bound_on_every_path(handler.body)
            bound |= completed | _bound_on_every_path(node.finalbody)
        elif isinstance(node, ast.With):
            bound |= _bound_on_every_path(node.body)
    return bound


def _bound_anywhere(body, imported):
    """Every top-level name a block can bind; import-bound ones go in `imported`."""
    bound = set()
    for node in body:
        names, from_import = _statement_bindings(node)
        bound |= names
        if from_import:
            imported |= names
        if isinstance(node, (ast.For, ast.AsyncFor)):
            bound |= set(_target_names(node.target))
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bound |= set(_target_names(item.optional_vars))
        for field in ('body', 'orelse', 'finalbody'):
            if isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
                bound |= _bound_anywhere(getattr(node, field, []) or [], imported)
        for handler in getattr(node, 'handlers', []) or []:
            bound |= _bound_anywhere(handler.body, imported)
    return bound


def read_dunder_all(tree, file_name):
    """Return (names, problem). names is None when there is no usable literal __all__."""
    found = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == '__all__' for target in targets):
                found.append(node)
    if not found:
        return None, f'{file_name} has no __all__'
    if len(found) > 1 or not isinstance(found[0], ast.Assign):
        return None, f'{file_name}: __all__ must be assigned once, as one literal list'
    value = found[0].value
    if not isinstance(value, (ast.List, ast.Tuple)) or not all(
        isinstance(element, ast.Constant) and isinstance(element.value, str) for element in value.elts
    ):
        return None, (
            f'{file_name}: __all__ must be a literal list of strings '
            f'(CodeQL and this test read only literals)'
        )
    return [element.value for element in value.elts], None


class CheckedModule:
    """A module whose __all__ this test keeps exact."""

    def __init__(self, name, source):
        self.name = name
        self.file_name = f'{name}.py'
        self.tree = ast.parse(source)
        self.imported = set()
        self.bound = _bound_anywhere(self.tree.body, self.imported)
        self.bound_every_path = _bound_on_every_path(self.tree.body)
        self.dunder_all, self.dunder_all_problem = read_dunder_all(self.tree, self.file_name)
        # The namespace other modules could reach before __all__ narrowed it.
        self.public = {name for name in self.bound if not name.startswith('_')}


# ---------------------------------------------------------------------------
# Every module: what it binds, uses and star-imports
# ---------------------------------------------------------------------------

class ModuleFacts:
    """What one module binds, uses and star-imports, read without importing it."""

    def __init__(self, name, source, label):
        self.name = name
        self.label = label
        tree = ast.parse(source)
        table = symtable.symtable(source, label, 'exec')
        self.bound = set()
        self.used = set()
        for symbol in table.get_symbols():
            if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace():
                self.bound.add(symbol.get_name())
            if symbol.is_referenced():
                self.used.add(symbol.get_name())
        self._collect_nested(table)

        self.star_imports = []
        self.from_imports = []          # (module, name)
        self.module_aliases = {}        # local alias -> module name
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                for alias in node.names:
                    if alias.name == '*':
                        self.star_imports.append((node.lineno, node.module))
                    else:
                        self.from_imports.append((node.module, alias.name))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.module_aliases[alias.asname] = alias.name
                    elif '.' not in alias.name:
                        self.module_aliases[alias.name] = alias.name
        self.star_imports = sorted(self.star_imports)   # (line, module), in file order
        self.dunder_all, _ = read_dunder_all(tree, label)
        # Module-level imports: where a name the module binds by import comes from
        # ((module, name), or (module, None) for `import module`), and the last line
        # that binds each name at module level. A star import below that line rebinds it.
        self.import_sources = {}
        self.binding_lines = {}
        for node in _module_level_nodes(tree.body):
            names, _ = _statement_bindings(node)
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                for alias in node.names:
                    if alias.name != '*':
                        self.import_sources[alias.asname or alias.name] = (node.module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.import_sources[alias.asname] = (alias.name, None)
                    else:
                        self.import_sources[alias.name.split('.')[0]] = (alias.name.split('.')[0], None)
            for name in names:
                self.binding_lines[name] = max(self.binding_lines.get(name, 0), node.lineno)

        self.attribute_uses = set()     # (module alias, attribute)
        self.globals_lookups = set()    # literal names read through globals()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                self.attribute_uses.add((node.value.id, node.attr))
            literal = _globals_lookup_literal(node)
            if literal:
                self.globals_lookups.add(literal)

    def _collect_nested(self, table):
        for child in table.get_children():
            for symbol in child.get_symbols():
                if symbol.is_global():
                    if symbol.is_referenced():
                        self.used.add(symbol.get_name())
                    if symbol.is_declared_global() and symbol.is_assigned():
                        self.bound.add(symbol.get_name())
            self._collect_nested(child)


def _module_level_nodes(body):
    """Statements that run at module level, including those inside if/try/with blocks."""
    for node in body:
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ('body', 'orelse', 'finalbody'):
            yield from _module_level_nodes(getattr(node, field, []) or [])
        for handler in getattr(node, 'handlers', []) or []:
            yield from _module_level_nodes(handler.body)


def _globals_lookup_literal(node):
    """'NAME' from globals().get('NAME', ...) or globals()['NAME'] when read."""
    def is_globals_call(candidate):
        return (
            isinstance(candidate, ast.Call) and isinstance(candidate.func, ast.Name)
            and candidate.func.id == 'globals' and not candidate.args
        )
    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == 'get' and is_globals_call(node.func.value)
        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
    ):
        return node.args[0].value
    if (
        isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and is_globals_call(node.value)
        and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)
    ):
        return node.slice.value
    return None


class StarUseResolver:
    """Follow star-import chains to find which module each used name comes from.

    It keeps two views of every module's star-importable namespace:
    - `open_namespaces` ignores the checked modules' __all__ lists: what other
      modules relied on before the lists narrowed them;
    - `namespaces` honors every __all__: what other modules get now.
    """

    def __init__(self, checked, modules):
        self.checked = checked
        self.modules = modules
        self.open_namespaces = self._public_namespaces(honor_checked_all=False)
        self.namespaces = self._public_namespaces(honor_checked_all=True)

    def _public_namespaces(self, honor_checked_all):
        namespaces = {name: set() for name in self.modules}
        changed = True
        while changed:
            changed = False
            for name, facts in self.modules.items():
                checked = self.checked.get(name)
                if facts.dunder_all is not None and (honor_checked_all or checked is None):
                    new = set(facts.dunder_all)
                else:
                    new = {bound for bound in facts.bound if not bound.startswith('_')}
                    if checked is not None:
                        new |= checked.public
                    for _, star in facts.star_imports:
                        new |= namespaces.get(star, set())
                if new != namespaces[name]:
                    namespaces[name] = new
                    changed = True
        return namespaces

    def origin(self, module_name, name, honor_checked_all=False, seen=None):
        """The module that binds `name` as seen from `module_name` (through star imports), or None.

        As at run time, the last module-level binding wins: a star import below the
        module's own binding of a name replaces it when it provides that name.
        """
        seen = seen or set()
        if module_name in seen or module_name not in self.modules:
            return None
        seen.add(module_name)
        facts = self.modules[module_name]
        checked = self.checked.get(module_name)
        own = name in facts.bound or (checked is not None and name in checked.bound)
        own_line = facts.binding_lines.get(name, float('inf'))
        namespaces = self.namespaces if honor_checked_all else self.open_namespaces
        for line, star in reversed(facts.star_imports):
            if own and own_line > line:
                return module_name
            if name in namespaces.get(star, set()):
                found = self.origin(star, name, honor_checked_all, seen)
                if found:
                    return found
        return module_name if own else None

    def definer(self, module_name, name, honor_checked_all=False):
        """The module that defines `name` as seen from `module_name`, or None.

        It follows star imports and module-level `from X import name` lines to the
        module that defines the name; a name imported from outside the application
        (logging, flask) belongs to the module that imports it.
        """
        seen = set()
        module_name = self.origin(module_name, name, honor_checked_all)
        while module_name is not None and (module_name, name) not in seen:
            seen.add((module_name, name))
            source = self.modules[module_name].import_sources.get(name)
            if source is None:
                return module_name
            source_module, source_name = source
            if source_name is None:
                return f'module {source_module}'
            if source_module not in self.modules:
                return f'{source_module}.{source_name}'
            found = self.origin(source_module, source_name, honor_checked_all)
            if found is None:
                return module_name
            module_name, name = found, source_name
        return module_name

    def reached_names(self):
        """(module, label, start, name, how) for every name a module takes from another module.

        A name counts when it reaches `start` through a star import: a name the
        module itself uses but does not bind (start is the module), or one it takes
        with `from start import name` or `start.name` that `start` does not bind.
        """
        for module_name, facts in self.modules.items():
            for name in sorted(facts.used | facts.globals_lookups):
                if name not in facts.bound and name not in IMPLICIT_NAMES:
                    yield module_name, facts.label, module_name, name, 'star import'
            for source_module, name in sorted(facts.from_imports):
                if source_module in self.modules:
                    yield module_name, facts.label, source_module, name, f'from {source_module} import {name}'
            for alias, attribute in sorted(facts.attribute_uses):
                target = facts.module_aliases.get(alias)
                if target in self.modules:
                    yield module_name, facts.label, target, attribute, f'{alias}.{attribute}'

    def checked_uses(self):
        """{checked module: {name: sorted 'module (how)' lines}} across all modules."""
        uses = {name: {} for name in self.checked}
        for _, label, start, name, how in self.reached_names():
            owner = self.origin(start, name)
            if owner in uses and owner != start and name not in self.checked[owner].imported:
                uses[owner].setdefault(name, set()).add(f'{label} ({how})')
        return {owner: {name: sorted(where) for name, where in names.items()} for owner, names in uses.items()}

    def lost_star_names(self):
        """(module, label, name, owner, now) for names a module no longer gets from the same definition.

        `now` is what the name resolves to with every __all__ honored (None when nothing provides it).
        """
        lost = set()
        for module_name, label, start, name, _ in self.reached_names():
            owner = self.origin(start, name)
            if owner is None or owner == start:
                continue
            before = self.definer(start, name)
            now = self.definer(start, name, honor_checked_all=True)
            if now != before:
                lost.add((module_name, label, name, owner, now))
        return sorted(lost, key=lambda item: tuple(str(part) for part in item))


def iter_python_files(directory):
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS)
        for file_name in sorted(files):
            if file_name.endswith('.py'):
                yield os.path.join(root, file_name)


def module_name_for(file_path):
    relative = os.path.relpath(file_path, APP_DIR)[:-3].replace(os.sep, '.')
    return relative[:-len('.__init__')] if relative.endswith('.__init__') else relative


def has_module_level_checked_star_import(source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.ImportFrom) and node.module in CHECKED_MODULES
        and any(alias.name == '*' for alias in node.names)
        for node in tree.body
    )


def load_repository():
    checked = {}
    modules = {}
    for file_path in iter_python_files(APP_DIR):
        name = module_name_for(file_path)
        source = read_file_text(file_path)
        label = os.path.relpath(file_path, REPO_ROOT).replace(os.sep, '/')
        modules[name] = ModuleFacts(name, source, label)
        if name in CHECKED_MODULES:
            checked[name] = CheckedModule(name, source)
    # Functional tests that star-import a checked module at module level use its names too.
    for file_path in iter_python_files(FUNCTIONAL_TESTS_DIR):
        source = read_file_text(file_path)
        if has_module_level_checked_star_import(source):
            label = os.path.relpath(file_path, REPO_ROOT).replace(os.sep, '/')
            modules[f'functional_tests:{label}'] = ModuleFacts(label, source, label)
    missing = set(CHECKED_MODULES) - set(checked)
    assert not missing, f'checked modules not found under {APP_DIR}: {sorted(missing)}'
    return checked, StarUseResolver(checked, modules)


def _where(lines):
    return '; '.join(lines[:4]) + (' ...' if len(lines) > 4 else '')


def find_problems(checked, resolver):
    """Return a list of readable problems; empty when every __all__ is exact."""
    problems = []
    all_uses = resolver.checked_uses()
    for module_name in sorted(checked):
        module = checked[module_name]
        file_name = module.file_name
        if module.dunder_all_problem:
            problems.append(module.dunder_all_problem)
        listed = module.dunder_all or []

        duplicates = sorted({name for name in listed if listed.count(name) > 1})
        if duplicates:
            problems.append(f'{file_name}: __all__ lists these names more than once: {duplicates}')

        for name in listed:
            if name in module.imported:
                problems.append(
                    f'{file_name}: __all__ lists {name!r}, which {file_name} binds by import. '
                    f'Import it in each module that uses it and remove it from __all__.'
                )
            elif name not in module.bound_every_path:
                problems.append(
                    f'{file_name}: __all__ lists {name!r}, which {file_name} does not define on every path. '
                    f'`from {module_name} import *` would raise AttributeError at startup where it is unbound.'
                )

        uses = all_uses[module_name]
        for name in sorted(uses):
            if name not in listed:
                problems.append(
                    f'Add {name!r} to {file_name} __all__; used through `from {module_name} import *` by: '
                    f'{_where(uses[name])}'
                )

        for name in listed:
            if name not in uses and name not in module.imported:
                problems.append(
                    f'Remove {name!r} from {file_name} __all__: no module takes it from {module_name}.'
                )

    for module_name, label, name, owner, now in resolver.lost_star_names():
        owner_module = checked.get(owner)
        if owner_module is not None and name in owner_module.imported:
            problems.append(
                f'{label} uses {name!r}, one of {owner_module.file_name}\'s imports, through '
                f'`from {owner} import *`, which no longer passes it on. '
                f'Import it in {label} instead, above its first star import.'
            )
        elif owner_module is not None and name not in (owner_module.dunder_all or []):
            continue  # Reported above against the owner's __all__.
        else:
            replaced = f' (it would now resolve to {now})' if now else ''
            problems.append(
                f'{label} uses {name!r} (bound in {owner}) through a chain of star imports that an __all__ '
                f'no longer passes on{replaced}. Import it directly in {label}.'
            )
    return problems


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def _inline(checked_sources, other_sources):
    checked = {name: CheckedModule(name, source) for name, source in checked_sources.items()}
    modules = {
        name: ModuleFacts(name, source, f'{name}.py')
        for name, source in {**checked_sources, **other_sources}.items()
    }
    return checked, StarUseResolver(checked, modules)


def test_resolver_follows_star_chains_and_local_bindings():
    """The resolver finds checked names through chains, and skips names a module binds itself."""
    print('🔍 Checking the star-use resolver on inline sources...')
    config_source = (
        'import tempfile\n'
        'from azure.cosmos import exceptions\n'
        'FLAG = True\n'
        'if FLAG:\n'
        '    ONE_BRANCH = 1\n'
        'try:\n'
        '    GUARDED = 1\n'
        'except ImportError:\n'
        '    raise\n'
        'cosmos_items_container = object()\n'
        'cosmos_other_container = object()\n'
        '__all__ = ["FLAG", "cosmos_items_container", "cosmos_other_container", "tempfile", "ONE_BRANCH", "MISSING"]\n'
    )
    checked, resolver = _inline({'config': config_source}, {
        'direct': 'from config import *\n'
                  'def run():\n'
                  '    tempfile.mkdtemp()\n'
                  '    return cosmos_items_container\n',
        'chain': 'from direct import *\n'
                 'FLAG = False\n'
                 'def check():\n'
                 '    return FLAG\n',
        'explicit': 'from direct import cosmos_other_container\n',
        'dynamic': 'from config import *\n'
                   'def load():\n'
                   '    return globals().get("cosmos_items_container")\n',
        'attribute': 'import direct as d\n'
                     'def read():\n'
                     '    return d.cosmos_other_container\n',
    })
    config = checked['config']
    assert config.dunder_all_problem is None
    assert config.imported == {'tempfile', 'exceptions'}
    assert 'GUARDED' in config.bound_every_path, 'a handler that re-raises must not hide a binding'
    assert 'ONE_BRANCH' not in config.bound_every_path

    uses = resolver.checked_uses()['config']
    assert set(uses) == {'cosmos_items_container', 'cosmos_other_container'}, uses
    assert any(line.startswith('explicit.py') for line in uses['cosmos_other_container'])
    assert any(line.startswith('attribute.py') for line in uses['cosmos_other_container'])
    assert any(line.startswith('dynamic.py') for line in uses['cosmos_items_container'])

    problems = '\n'.join(find_problems(checked, resolver))
    assert "'tempfile'" in problems and 'binds by import' in problems
    assert "'ONE_BRANCH'" in problems and 'every path' in problems
    assert "'MISSING'" in problems
    assert "Remove 'FLAG'" in problems, 'chain.py rebinds FLAG, so nothing takes it from config'
    print('✅ Resolver follows star chains, explicit imports, attributes and globals() lookups')


def test_resolver_finds_names_lost_through_a_two_module_chain():
    """A name defined in A that reached C through B's star import is lost once B has an __all__."""
    print('🔍 Checking a two-module star chain on inline sources...')
    module_a = (
        'import logging\n'
        'def helper():\n'
        '    return logging.getLogger()\n'
        '__all__ = ["helper"]\n'
    )
    module_b = (
        'from module_a import *\n'
        'def b_only():\n'
        '    return helper()\n'
        '__all__ = ["b_only"]\n'
    )
    module_c = (
        'from module_b import *\n'
        'def run():\n'
        '    logging.info("ready")\n'
        '    return helper(), b_only()\n'
    )
    checked, resolver = _inline({'module_a': module_a, 'module_b': module_b}, {'module_c': module_c})
    uses = resolver.checked_uses()
    assert set(uses['module_a']) == {'helper'}, uses
    assert set(uses['module_b']) == {'b_only'}, uses
    lost = {(name, owner) for _, _, name, owner, _ in resolver.lost_star_names()}
    assert ('helper', 'module_a') in lost, lost
    problems = '\n'.join(find_problems(checked, resolver))
    assert "module_c.py uses 'helper' (bound in module_a)" in problems, problems
    assert "module_c.py uses 'logging', one of module_a.py's imports" in problems, problems

    fixed_c = 'import logging\nfrom module_a import helper\n' + module_c
    checked, resolver = _inline({'module_a': module_a, 'module_b': module_b}, {'module_c': fixed_c})
    assert find_problems(checked, resolver) == [], find_problems(checked, resolver)
    print('✅ Names that reached a module only through another module\'s star import are reported')


def test_checked_modules_all_list_exactly_what_other_modules_use():
    """Each checked module's __all__ must list exactly the names other modules take from it."""
    print(f'🔍 Comparing __all__ with star-import uses for: {", ".join(CHECKED_MODULES)}...')
    checked, resolver = load_repository()
    problems = find_problems(checked, resolver)
    assert not problems, 'An __all__ list is out of date:\n- ' + '\n- '.join(problems)
    counts = ', '.join(f'{name} {len(checked[name].dunder_all)}' for name in CHECKED_MODULES)
    print(f'✅ Every checked __all__ is exact ({counts}) and no module lost a star-imported name')


if __name__ == '__main__':
    failed = False
    for test in (
        test_resolver_follows_star_chains_and_local_bindings,
        test_resolver_finds_names_lost_through_a_two_module_chain,
        test_checked_modules_all_list_exactly_what_other_modules_use,
    ):
        try:
            test()
        except AssertionError as error:
            failed = True
            print(f'❌ {test.__name__} failed: {error}')
    sys.exit(1 if failed else 0)
