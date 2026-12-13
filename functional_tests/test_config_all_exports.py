# test_config_all_exports.py
#!/usr/bin/env python3
"""
Functional test for config.py's explicit __all__.
Version: 1.0.198
Implemented in: 1.0.198

This test ensures that config.py's __all__ lists exactly the names other modules
take from it through `from config import *`: every listed name is one config.py
defines on every path (so the star import cannot fail at startup), none is one of
config.py's own imports (a module that uses tempfile, exceptions or a credential
class imports it itself), every name a star-importing module uses from config is
listed, and every listed name has at least one such user.

The check is static (ast and symtable). It never imports config.py, which builds
live Azure clients at import time, so it runs offline in CI.
"""

import ast
import builtins
import os
import symtable
import sys


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO_ROOT, 'application', 'single_app')
CONFIG_PATH = os.path.join(APP_DIR, 'config.py')
FUNCTIONAL_TESTS_DIR = os.path.join(REPO_ROOT, 'functional_tests')
SKIPPED_DIRS = {'__pycache__', 'node_modules', 'static', 'templates', '.venv', 'venv'}
IMPLICIT_NAMES = set(dir(builtins)) | {
    '__file__', '__name__', '__doc__', '__package__', '__spec__', '__builtins__',
    '__path__', '__loader__', '__cached__', '__debug__', '__annotations__',
}


def read_file_text(file_path):
    with open(file_path, 'r', encoding='utf-8-sig') as file_handle:
        return file_handle.read()


# ---------------------------------------------------------------------------
# config.py: what it binds, what it binds on every path, and its __all__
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


def read_dunder_all(tree):
    """Return (names, problem). names is None when there is no usable literal __all__."""
    found = []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == '__all__' for target in targets):
                found.append(node)
    if not found:
        return None, 'config.py has no __all__'
    if len(found) > 1 or not isinstance(found[0], ast.Assign):
        return None, '__all__ must be assigned once, as one literal list'
    value = found[0].value
    if not isinstance(value, (ast.List, ast.Tuple)) or not all(
        isinstance(element, ast.Constant) and isinstance(element.value, str) for element in value.elts
    ):
        return None, '__all__ must be a literal list of strings (CodeQL and this test read only literals)'
    return [element.value for element in value.elts], None


class ConfigModule:
    def __init__(self, source):
        self.tree = ast.parse(source)
        self.imported = set()
        self.bound = _bound_anywhere(self.tree.body, self.imported)
        self.bound_every_path = _bound_on_every_path(self.tree.body)
        self.dunder_all, self.dunder_all_problem = read_dunder_all(self.tree)
        # The namespace other modules could reach before __all__ narrowed it.
        self.public = {name for name in self.bound if not name.startswith('_')}


# ---------------------------------------------------------------------------
# Other modules: which config names each one uses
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
        self.dunder_all = None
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
        self.star_imports = [module for _, module in sorted(self.star_imports)]
        names, _ = read_dunder_all(tree)
        self.dunder_all = names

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


class ConfigUseResolver:
    """Follow star-import chains to find the config names each module relies on."""

    def __init__(self, config, modules):
        self.config = config
        self.modules = modules
        self.namespaces = self._public_namespaces()

    def _public_namespaces(self):
        namespaces = {name: set() for name in self.modules}
        namespaces['config'] = set(self.config.public)
        changed = True
        while changed:
            changed = False
            for name, facts in self.modules.items():
                if facts.dunder_all is not None:
                    new = set(facts.dunder_all)
                else:
                    new = {bound for bound in facts.bound if not bound.startswith('_')}
                    for star in facts.star_imports:
                        new |= namespaces.get(star, set())
                if new != namespaces[name]:
                    namespaces[name] = new
                    changed = True
        return namespaces

    def origin(self, module_name, name, seen=None):
        """The module that defines `name` as seen from `module_name`, or None."""
        if module_name == 'config':
            return 'config' if name in self.config.bound else None
        seen = seen or set()
        if module_name in seen or module_name not in self.modules:
            return None
        seen.add(module_name)
        facts = self.modules[module_name]
        if name in facts.bound:
            return module_name
        for star in reversed(facts.star_imports):
            if name in self.namespaces.get(star, set()):
                found = self.origin(star, name, seen)
                if found:
                    return found
        return None

    def config_uses(self):
        """{config name: sorted list of 'module: how' lines} across all modules."""
        uses = {}

        def record(name, where):
            uses.setdefault(name, set()).add(where)

        for module_name, facts in self.modules.items():
            for name in facts.used | facts.globals_lookups:
                if name in facts.bound or name in IMPLICIT_NAMES:
                    continue
                if self.origin(module_name, name) == 'config':
                    record(name, f'{facts.label} (star import)')
            for source_module, name in facts.from_imports:
                if source_module in self.modules and self.origin(source_module, name) == 'config':
                    record(name, f'{facts.label} (from {source_module} import {name})')
            for alias, attribute in facts.attribute_uses:
                target = facts.module_aliases.get(alias)
                if target in self.modules and self.origin(target, attribute) == 'config':
                    record(attribute, f'{facts.label} ({alias}.{attribute})')
        return {name: sorted(where) for name, where in uses.items()}


def iter_python_files(directory):
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS)
        for file_name in sorted(files):
            if file_name.endswith('.py'):
                yield os.path.join(root, file_name)


def module_name_for(file_path):
    relative = os.path.relpath(file_path, APP_DIR)[:-3].replace(os.sep, '.')
    return relative[:-len('.__init__')] if relative.endswith('.__init__') else relative


def has_module_level_config_star_import(source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.ImportFrom) and node.module == 'config'
        and any(alias.name == '*' for alias in node.names)
        for node in tree.body
    )


def load_repository():
    config = ConfigModule(read_file_text(CONFIG_PATH))
    modules = {}
    for file_path in iter_python_files(APP_DIR):
        if os.path.abspath(file_path) == os.path.abspath(CONFIG_PATH):
            continue
        label = os.path.relpath(file_path, REPO_ROOT).replace(os.sep, '/')
        modules[module_name_for(file_path)] = ModuleFacts(module_name_for(file_path), read_file_text(file_path), label)
    # Functional tests that star-import config at module level use its names too.
    for file_path in iter_python_files(FUNCTIONAL_TESTS_DIR):
        source = read_file_text(file_path)
        if has_module_level_config_star_import(source):
            label = os.path.relpath(file_path, REPO_ROOT).replace(os.sep, '/')
            modules[f'functional_tests:{label}'] = ModuleFacts(label, source, label)
    return config, ConfigUseResolver(config, modules)


def find_problems(config, resolver):
    """Return a list of readable problems; empty when __all__ is exact."""
    problems = []
    if config.dunder_all_problem:
        problems.append(config.dunder_all_problem)
    listed = config.dunder_all or []

    duplicates = sorted({name for name in listed if listed.count(name) > 1})
    if duplicates:
        problems.append(f'__all__ lists these names more than once: {duplicates}')

    for name in listed:
        if name in config.imported:
            problems.append(
                f'__all__ lists {name!r}, which config.py binds by import. '
                f'Import it in each module that uses it and remove it from __all__.'
            )
        elif name not in config.bound_every_path:
            problems.append(
                f'__all__ lists {name!r}, which config.py does not define on every path. '
                f'`from config import *` would raise AttributeError at startup where it is unbound.'
            )

    uses = resolver.config_uses()
    for name in sorted(uses):
        if name in listed:
            continue
        where = '; '.join(uses[name][:4]) + (' ...' if len(uses[name]) > 4 else '')
        if name in config.imported:
            problems.append(
                f'{name!r} is one of config.py\'s imports, used through `from config import *` by: {where}. '
                f'Import it in that module instead (above its `from config import *` line).'
            )
        else:
            problems.append(f'Add {name!r} to config.py __all__; used through `from config import *` by: {where}')

    for name in listed:
        if name not in uses and name not in config.imported:
            problems.append(
                f'Remove {name!r} from config.py __all__: no module takes it through `from config import *`.'
            )
    return problems


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_resolver_follows_star_chains_and_local_bindings():
    """The resolver finds config names through chains, and skips names a module binds itself."""
    print('🔍 Checking the config-use resolver on inline sources...')
    config = ConfigModule(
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
    assert config.dunder_all_problem is None
    assert config.imported == {'tempfile', 'exceptions'}
    assert 'GUARDED' in config.bound_every_path, 'a handler that re-raises must not hide a binding'
    assert 'ONE_BRANCH' not in config.bound_every_path

    modules = {
        'direct': ModuleFacts('direct', 'from config import *\n'
                                        'def run():\n'
                                        '    tempfile.mkdtemp()\n'
                                        '    return cosmos_items_container\n', 'direct.py'),
        'chain': ModuleFacts('chain', 'from direct import *\n'
                                      'FLAG = False\n'
                                      'def check():\n'
                                      '    return FLAG\n', 'chain.py'),
        'explicit': ModuleFacts('explicit', 'from direct import cosmos_other_container\n', 'explicit.py'),
        'dynamic': ModuleFacts('dynamic', 'from config import *\n'
                                          'def load():\n'
                                          '    return globals().get("cosmos_items_container")\n', 'dynamic.py'),
        'attribute': ModuleFacts('attribute', 'import direct as d\n'
                                              'def read():\n'
                                              '    return d.cosmos_other_container\n', 'attribute.py'),
    }
    resolver = ConfigUseResolver(config, modules)
    uses = resolver.config_uses()
    assert set(uses) == {'tempfile', 'cosmos_items_container', 'cosmos_other_container'}, uses
    assert any(line.startswith('explicit.py') for line in uses['cosmos_other_container'])
    assert any(line.startswith('attribute.py') for line in uses['cosmos_other_container'])
    assert any(line.startswith('dynamic.py') for line in uses['cosmos_items_container'])

    problems = '\n'.join(find_problems(config, resolver))
    assert "'tempfile'" in problems and 'binds by import' in problems
    assert "'ONE_BRANCH'" in problems and 'every path' in problems
    assert "'MISSING'" in problems
    assert "Remove 'FLAG'" in problems, 'chain.py rebinds FLAG, so nothing takes it from config'
    print('✅ Resolver follows star chains, explicit imports, attributes and globals() lookups')


def test_config_all_lists_exactly_what_star_importers_use():
    """config.py __all__ must list exactly the config names star-importing modules use."""
    print('🔍 Comparing config.py __all__ with what star-importing modules use...')
    config, resolver = load_repository()
    problems = find_problems(config, resolver)
    assert not problems, 'config.py __all__ is out of date:\n- ' + '\n- '.join(problems)
    print(f'✅ config.py __all__ lists exactly the {len(config.dunder_all)} names other modules take from it')


if __name__ == '__main__':
    failed = False
    for test in (
        test_resolver_follows_star_chains_and_local_bindings,
        test_config_all_lists_exactly_what_star_importers_use,
    ):
        try:
            test()
        except AssertionError as error:
            failed = True
            print(f'❌ {test.__name__} failed: {error}')
    sys.exit(1 if failed else 0)
