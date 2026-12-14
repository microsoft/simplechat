# test_import_layering.py
#!/usr/bin/env python3
"""
Functional test for the import layering guard of application/single_app.
Version: 1.0.214
Implemented in: 1.0.214

This test ensures that application modules import only from their own band or a
lower one, and that their imports form no cycle. The bands, the band of every
module, and the import links that break the rule today are in
functional_tests/import_layers.json:

- every module under application/single_app has a band, and no band entry names a
  module that is gone;
- every import that is not on the allow-list points to the same band or lower;
- the imports that are not on the allow-list form no cycle;
- every allow-listed link still exists and is still needed (it points upward or
  closes a cycle), so a fixed link leaves the list in the same change;
- an import_module call whose argument is not a literal string is made only by a
  module listed under "loaders", which says what that module loads. What a loader
  loads by computed name (plugins found by file name, format adapters chosen at
  run time) is not in the graph, so the list of loaders may only shrink too;
- a module that another module star-imports defines __all__, unless it is listed
  under "star_targets_without_all".

An import inside a function counts like one at the top of the file, and so does
importlib.import_module("literal"): a cycle hidden in a function is still a cycle.
Imports under `if TYPE_CHECKING:` are skipped, since they never run. Imports of
packages outside application/single_app are outside the graph.

allowed_links, star_targets_without_all and loaders may only shrink
(scripts/check_import_layers_shrink.py). The check is static (ast only); it never
imports the application, so it runs offline in CI.

Run `python functional_tests/test_import_layering.py --update` to give new modules
their lowest possible band and to drop band entries, allow-list links and
star_targets_without_all entries that are gone or no longer needed. It never adds
to the allow-list.
"""

import ast
import json
import os
import sys
from collections import defaultdict


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO_ROOT, 'application', 'single_app')
LAYERS_PATH = os.path.join(REPO_ROOT, 'functional_tests', 'import_layers.json')
SKIPPED_DIRS = {'__pycache__', 'node_modules', 'static', 'templates', '.venv', 'venv'}
APP_PREFIXES = ('application.single_app.', 'single_app.')


def read_file_text(file_path):
    with open(file_path, 'r', encoding='utf-8-sig') as file_handle:
        return file_handle.read()


def iter_python_files(directory):
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_DIRS)
        for file_name in sorted(files):
            if file_name.endswith('.py'):
                yield os.path.join(root, file_name)


def module_name_for(file_path, app_dir=APP_DIR):
    relative = os.path.relpath(file_path, app_dir)[:-3].replace(os.sep, '.')
    return relative[:-len('.__init__')] if relative.endswith('.__init__') else relative


# ---------------------------------------------------------------------------
# The import graph
# ---------------------------------------------------------------------------

class ImportGraph:
    """Project modules, their sources, and every import link between them.

    links maps (importer, imported) to a sorted list of line numbers. computed
    maps a module to the lines of its import_module calls whose argument is not
    a literal string. parse_errors maps a module to its syntax error.
    """

    def __init__(self, sources, labels, packages):
        self.sources = sources
        self.labels = labels
        self.packages = packages
        self.links = defaultdict(set)
        self.computed = defaultdict(list)
        self.parse_errors = {}
        self.has_all = set()
        self.star_imported = defaultdict(set)
        for name in sorted(sources):
            self._read(name)
        self.links = {pair: sorted(lines) for pair, lines in self.links.items()}

    def label(self, name):
        return self.labels.get(name, f'{name}.py')

    def where(self, importer, imported):
        lines = self.links.get((importer, imported), [])
        return f'{self.label(importer)}:{",".join(str(line) for line in lines)}'

    def resolve(self, dotted):
        """The longest project module that a dotted name names, or None."""
        for prefix in APP_PREFIXES:
            if dotted.startswith(prefix):
                dotted = dotted[len(prefix):]
        parts = dotted.split('.')
        for end in range(len(parts), 0, -1):
            candidate = '.'.join(parts[:end])
            if candidate in self.sources:
                return candidate
        return None

    def _read(self, name):
        try:
            tree = ast.parse(self.sources[name], filename=self.label(name))
        except SyntaxError as error:
            self.parse_errors[name] = str(error)
            return
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else (
                [node.target] if isinstance(node, ast.AnnAssign) else [])
            if any(isinstance(target, ast.Name) and target.id == '__all__' for target in targets):
                self.has_all.add(name)
        package = name.split('.') if name in self.packages else name.split('.')[:-1]
        for node in _runtime_imports(tree):
            if isinstance(node, ast.Call):
                argument = node.args[0] if node.args else None
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    self._add(name, self.resolve(argument.value), node.lineno)
                else:
                    self.computed[name].append(node.lineno)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self._add(name, self.resolve(alias.name), node.lineno)
            else:
                base = node.module or ''
                if node.level:
                    anchor = package[:len(package) - (node.level - 1)]
                    base = '.'.join(anchor + ([base] if base else []))
                base_module = self.resolve(base) if base else None
                for alias in node.names:
                    if alias.name == '*':
                        if base_module:
                            self._add(name, base_module, node.lineno)
                            self.star_imported[base_module].add(name)
                        continue
                    submodule = self.resolve(f'{base}.{alias.name}' if base else alias.name)
                    if submodule and submodule != base_module and (
                            base_module is None or submodule.startswith(base_module + '.')):
                        self._add(name, submodule, node.lineno)
                    else:
                        self._add(name, base_module, node.lineno)

    def _add(self, importer, imported, line):
        if imported and imported != importer:
            self.links[(importer, imported)].add(line)

    def adjacency(self, skip=()):
        graph = defaultdict(set)
        for importer, imported in self.links:
            if (importer, imported) not in skip:
                graph[importer].add(imported)
        return graph


def _runtime_imports(tree):
    """Import, ImportFrom and import_module/__import__ calls that can run (not under TYPE_CHECKING)."""
    found = []

    def visit(node):
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            found.append(node)
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', '')
            if called in ('import_module', '__import__'):
                found.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def _is_type_checking(test):
    return (isinstance(test, ast.Name) and test.id == 'TYPE_CHECKING') or (
        isinstance(test, ast.Attribute) and test.attr == 'TYPE_CHECKING')


def load_graph(app_dir=APP_DIR):
    sources, labels, packages = {}, {}, set()
    for file_path in iter_python_files(app_dir):
        name = module_name_for(file_path, app_dir)
        if name == '__init__':
            continue  # application/single_app is not imported as a package
        sources[name] = read_file_text(file_path)
        labels[name] = os.path.relpath(file_path, REPO_ROOT).replace(os.sep, '/')
        if file_path.endswith('__init__.py'):
            packages.add(name)
    return ImportGraph(sources, labels, packages)


def load_layers(path=LAYERS_PATH):
    with open(path, 'r', encoding='utf-8') as handle:
        return json.load(handle)


# ---------------------------------------------------------------------------
# Graph helpers
# ---------------------------------------------------------------------------

def reaches(graph, start, goal):
    seen, stack = set(), [start]
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, ()))
    return False


def strongly_connected(graph, nodes):
    """Tarjan's algorithm, iterative. Returns components with more than one module."""
    index, low, on_stack, stack, result = {}, {}, set(), [], []
    counter = [0]
    for root in sorted(nodes):
        if root in index:
            continue
        work = [(root, iter(sorted(graph.get(root, ()))))]
        index[root] = low[root] = counter[0]
        counter[0] += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter[0]
                    counter[0] += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(graph.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1:
                    result.append(sorted(component))
    return result


def cycle_path(graph, component):
    """One cycle through the first module of a component, as a list of modules."""
    members = set(component)
    start = component[0]
    previous = {}
    queue = [start]
    while queue:
        node = queue.pop(0)
        for child in sorted(graph.get(node, ())):
            if child not in members:
                continue
            if child == start:
                path = [node]
                while path[-1] != start:
                    path.append(previous[path[-1]])
                return list(reversed(path)) + [start]
            if child not in previous:
                previous[child] = node
                queue.append(child)
    return component + [start]


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------

def find_problems(graph, layers):
    """Return readable problems; empty when the imports follow the layering."""
    problems = []
    band_names = layers['bands']
    rank = {band: position for position, band in enumerate(band_names)}
    modules = layers['modules']
    allowed = {tuple(pair) for pair in layers['allowed_links']}
    loaders = layers.get('loaders', {})

    for name, error in sorted(graph.parse_errors.items()):
        problems.append(f'{graph.label(name)} does not parse: {error}')

    for name in sorted(set(graph.sources) - set(modules)):
        problems.append(
            f'{graph.label(name)} has no band in functional_tests/import_layers.json. '
            f'Give it the lowest band it can import from (run this test with --update).')
    for name in sorted(set(modules) - set(graph.sources)):
        problems.append(f'import_layers.json gives a band to {name}, which no longer exists.')
    for name, band in sorted(modules.items()):
        if band not in rank:
            problems.append(f'{name} has band "{band}", which is not one of {band_names}.')
    if problems:
        return problems

    for (importer, imported) in sorted(graph.links):
        if (importer, imported) in allowed:
            continue
        if rank[modules[importer]] < rank[modules[imported]]:
            problems.append(
                f'{graph.where(importer, imported)}: {importer} ({modules[importer]}) imports '
                f'{imported} ({modules[imported]}), a higher band. Move what it needs down, pass it '
                f'in as an argument, or register it once at startup.')

    kept = graph.adjacency(skip=allowed)
    for component in strongly_connected(kept, graph.sources):
        path = cycle_path(kept, component)
        steps = ' -> '.join(
            f'{importer} ({graph.where(importer, imported)})' for importer, imported in zip(path, path[1:]))
        problems.append(f'Import cycle of {len(component)} modules: {steps} -> {path[0]}')

    for importer, imported in sorted(allowed):
        if (importer, imported) not in graph.links:
            problems.append(
                f'Allow-listed link {importer} -> {imported} no longer exists: '
                f'take it off allowed_links in import_layers.json.')
            continue
        upward = importer in modules and imported in modules and rank[modules[importer]] < rank[modules[imported]]
        if not upward and not reaches(kept, imported, importer):
            problems.append(
                f'Allow-listed link {importer} -> {imported} is no longer needed (it points down and '
                f'closes no cycle): take it off allowed_links in import_layers.json.')
            # Taken off, it is a kept link: a later link that closes a cycle with it stays needed.
            kept[importer].add(imported)

    for name, lines in sorted(graph.computed.items()):
        if name not in loaders:
            problems.append(
                f'{graph.label(name)}:{",".join(map(str, lines))} calls import_module with a computed '
                f'name. Import the module by name, or declare {name} under "loaders" with what it loads.')
    for name in sorted(set(loaders) - set(graph.computed)):
        problems.append(f'"loaders" names {name}, which makes no computed import_module call.')

    exempt = set(layers.get('star_targets_without_all', []))
    for target in sorted(graph.star_imported):
        if target not in graph.has_all and target not in exempt:
            importers = ', '.join(sorted(graph.star_imported[target]))
            problems.append(
                f'{graph.label(target)} is star-imported (by {importers}) but defines no __all__.')
    for target in sorted(exempt):
        if target in graph.has_all or target not in graph.star_imported:
            problems.append(
                f'star_targets_without_all lists {target}, which now has __all__ or is no longer '
                f'star-imported: take it off the list.')
    return problems


# ---------------------------------------------------------------------------
# --update: bands for new modules, and drop what is gone
# ---------------------------------------------------------------------------

def lowest_band(name, graph, modules, layers):
    """The lowest band whose rule a module meets, given the bands of what it imports."""
    bands = layers['bands']
    if name in layers.get('named_bands', {}):
        return layers['named_bands'][name]
    for prefix, band in layers.get('prefix_bands', {}).items():
        if name.split('.')[-1].startswith(prefix):
            return band
    allowed = {tuple(pair) for pair in layers['allowed_links']}
    highest = 0
    for (importer, imported) in graph.links:
        if importer == name and (importer, imported) not in allowed and imported in modules:
            highest = max(highest, bands.index(modules[imported]))
    floor = layers.get('floor_above', {}).get(bands[highest])
    return floor or bands[highest]


def update_layers(graph, layers):
    modules = dict(layers['modules'])
    for name in list(modules):
        if name not in graph.sources:
            del modules[name]
    new = sorted(set(graph.sources) - set(modules))
    for _ in range(len(new) + 1):
        changed = False
        for name in new:
            band = lowest_band(name, graph, {**modules}, layers)
            if modules.get(name) != band:
                modules[name] = band
                changed = True
        if not changed:
            break
    layers['modules'] = dict(sorted(modules.items()))
    rank = {band: position for position, band in enumerate(layers['bands'])}
    allowed = sorted(tuple(pair) for pair in layers['allowed_links'] if tuple(pair) in graph.links)
    kept = graph.adjacency(skip=set(allowed))
    needed = []
    for importer, imported in allowed:
        upward = rank[modules[importer]] < rank[modules[imported]]
        if upward or reaches(kept, imported, importer):
            needed.append([importer, imported])
        else:
            kept[importer].add(imported)
    layers['allowed_links'] = sorted(needed)
    layers['star_targets_without_all'] = sorted(
        target for target in layers.get('star_targets_without_all', [])
        if target in graph.star_imported and target not in graph.has_all)
    return layers, new


def write_layers(layers, path=LAYERS_PATH):
    """One entry per line, so a change shows as a small diff."""
    lines = ['{']
    keys = [key for key in layers if key not in ('allowed_links', 'star_targets_without_all', 'modules')]
    for key in keys:
        lines.append(f'  {json.dumps(key)}: {json.dumps(layers[key], ensure_ascii=False)},')
    lines.append('  "allowed_links": [')
    pairs = layers['allowed_links']
    lines += [f'    {json.dumps(pair)}{"," if i < len(pairs) - 1 else ""}' for i, pair in enumerate(pairs)]
    lines.append('  ],')
    lines.append('  "star_targets_without_all": [')
    stars = layers['star_targets_without_all']
    lines += [f'    {json.dumps(name)}{"," if i < len(stars) - 1 else ""}' for i, name in enumerate(stars)]
    lines.append('  ],')
    lines.append('  "modules": {')
    items = list(layers['modules'].items())
    lines += [f'    {json.dumps(name)}: {json.dumps(band)}{"," if i < len(items) - 1 else ""}'
              for i, (name, band) in enumerate(items)]
    lines.append('  }')
    lines.append('}')
    with open(path, 'w', encoding='utf-8', newline='\n') as handle:
        handle.write('\n'.join(lines) + '\n')


# ---------------------------------------------------------------------------
# Self-tests on inline module sets
# ---------------------------------------------------------------------------

def _inline(sources, packages=()):
    return ImportGraph(dict(sources), {}, set(packages))


def _inline_layers(modules, allowed=(), loaders=None, stars=()):
    return {
        'bands': ['base', 'platform', 'services', 'routes', 'app'],
        'loaders': loaders or {},
        'allowed_links': [list(pair) for pair in allowed],
        'star_targets_without_all': list(stars),
        'modules': dict(modules),
    }


def test_graph_counts_function_local_and_literal_dynamic_imports():
    """Imports inside functions and import_module("literal") are links; TYPE_CHECKING imports are not."""
    print('🔍 Checking which imports the graph records...')
    graph = _inline({
        'config': 'import os\n',
        'pkg': '',
        'pkg.helpers': 'from . import sibling\n',
        'pkg.sibling': 'X = 1\n',
        'service': (
            'from typing import TYPE_CHECKING\n'
            'import importlib\n'
            'if TYPE_CHECKING:\n'
            '    import route_home\n'
            'def run():\n'
            '    from config import VERSION\n'
            '    importlib.import_module("pkg.helpers")\n'
            '    name = "x"\n'
            '    importlib.import_module(name)\n'
        ),
        'route_home': 'from service import *\nfrom pkg import helpers\n',
    }, packages=['pkg'])
    assert graph.links == {
        ('pkg.helpers', 'pkg.sibling'): [1],
        ('service', 'config'): [6],
        ('service', 'pkg.helpers'): [7],
        ('route_home', 'service'): [1],
        ('route_home', 'pkg.helpers'): [2],
    }, graph.links
    assert dict(graph.computed) == {'service': [9]}, graph.computed
    assert dict(graph.star_imported) == {'service': {'route_home'}}, graph.star_imported
    print('✅ Function-local and literal import_module links are recorded; TYPE_CHECKING is skipped')


def test_upward_imports_and_cycles_are_reported_unless_allow_listed():
    """A hidden upward import fails; on the allow-list it passes; a fixed link must leave the list."""
    print('🔍 Checking upward imports, cycles and the allow-list on inline modules...')
    sources = {
        'config': 'def get():\n    from functions_search import search\n    return search\n',
        'functions_search': 'import config\nfrom functions_group import owner\ndef search():\n    return 1\n',
        'functions_group': 'def owner():\n    from functions_search import search\n    return search()\n',
    }
    modules = {'config': 'platform', 'functions_search': 'services', 'functions_group': 'services'}
    problems = find_problems(_inline(sources), _inline_layers(modules))
    assert any('config (platform) imports functions_search (services), a higher band' in p for p in problems), problems
    assert any(p.startswith('Import cycle of 3 modules: config') for p in problems), problems
    allowed = [('config', 'functions_search'), ('functions_group', 'functions_search')]
    assert find_problems(_inline(sources), _inline_layers(modules, allowed)) == []
    fixed = dict(sources, functions_group='def owner(search):\n    return search()\n')
    problems = find_problems(_inline(fixed), _inline_layers(modules, allowed))
    assert problems == [
        'Allow-listed link functions_group -> functions_search no longer exists: '
        'take it off allowed_links in import_layers.json.'], problems
    print('✅ Upward links and cycles fail; allow-listed ones pass; a fixed link must leave the list')


def test_allow_listed_link_that_is_no_longer_needed_must_leave_the_list():
    """A link that now points down and closes no cycle is reported, and --update drops it."""
    print('🔍 Checking that an allow-listed link nobody needs is reported...')
    sources = {
        'functions_a': 'def f():\n    from functions_b import g\n',
        'functions_b': 'def g():\n    return 1\n',
    }
    layers = _inline_layers({'functions_a': 'services', 'functions_b': 'services'}, [('functions_a', 'functions_b')])
    problems = find_problems(_inline(sources), layers)
    assert len(problems) == 1 and 'is no longer needed' in problems[0], problems
    updated, _ = update_layers(_inline(sources), layers)
    assert updated['allowed_links'] == [], updated['allowed_links']
    print('✅ A link that is no longer needed is reported and dropped by --update')


def test_new_and_gone_modules_computed_imports_and_star_targets():
    """Band entries follow the files; computed imports need a loader; star targets need __all__."""
    print('🔍 Checking band entries, loaders and __all__ on star-imported modules...')
    sources = {
        'config': 'import os\n',
        'functions_new': 'import config\n',
        'helpers': '__all__ = ["x"]\nx = 1\n',
        'loader': 'import importlib\ndef load(n):\n    return importlib.import_module(n)\n',
        'route_x': 'from functions_new import *\nfrom helpers import *\n',
    }
    layers = _inline_layers({'config': 'platform', 'helpers': 'base', 'loader': 'base',
                             'route_x': 'routes', 'gone': 'base'})
    problems = find_problems(_inline(sources), layers)
    assert any('functions_new.py has no band' in p for p in problems), problems
    assert any('gives a band to gone, which no longer exists' in p for p in problems), problems
    layers['prefix_bands'] = {'route_': 'routes'}
    layers['floor_above'] = {'platform': 'services'}
    updated, new = update_layers(_inline(sources), layers)
    assert new == ['functions_new'] and updated['modules']['functions_new'] == 'services', updated['modules']
    assert 'gone' not in updated['modules']
    problems = find_problems(_inline(sources), updated)
    assert any('loader.py:3 calls import_module with a computed name' in p for p in problems), problems
    assert any('functions_new.py is star-imported (by route_x) but defines no __all__' in p for p in problems), problems
    assert not any('helpers.py is star-imported' in p for p in problems), problems
    updated['loaders'] = {'loader': ['helpers']}
    updated['star_targets_without_all'] = ['functions_new']
    assert find_problems(_inline(sources), updated) == []
    print('✅ New and gone modules, undeclared loaders and missing __all__ lists are reported')


def test_shrink_script_rejects_new_entries():
    """scripts/check_import_layers_shrink.py fails on an added allowed link, star target or loader."""
    print('🔍 Checking the shrink-only rule of the import layering lists...')
    sys.path.insert(0, os.path.join(REPO_ROOT, 'scripts'))
    try:
        import check_import_layers_shrink as shrink
    finally:
        sys.path.pop(0)
    base = json.dumps(_inline_layers({}, [('a', 'b')], {'loader': 'plugins'}, ['route_x']))
    assert shrink.new_entries('', base) == [], 'the change that adds the file sets the starting lists'
    assert shrink.new_entries(base, json.dumps(_inline_layers({}, [], {}, []))) == []
    grown = json.dumps(_inline_layers({}, [('a', 'b'), ('c', 'd')], {'loader': 'plugins', 'other': 'x'},
                                      ['route_x', 'route_y']))
    assert shrink.new_entries(base, grown) == [
        ('allowed_links', 'c -> d'), ('loaders', 'other'), ('star_targets_without_all', 'route_y')]
    print('✅ Added allowed links, star targets and loaders are rejected; removals pass')


# ---------------------------------------------------------------------------
# The repository
# ---------------------------------------------------------------------------

def test_application_imports_follow_the_layering():
    """Every application import points to its own band or lower, with no cycle, outside the allow-list."""
    print('🔍 Reading the import graph of application/single_app...')
    graph = load_graph()
    layers = load_layers()
    problems = find_problems(graph, layers)
    assert not problems, (
        'The imports of application/single_app break the layering '
        '(functional_tests/import_layers.json):\n- ' + '\n- '.join(problems))
    counts = defaultdict(int)
    for band in layers['modules'].values():
        counts[band] += 1
    summary = ', '.join(f'{band} {counts[band]}' for band in layers['bands'])
    print(f'✅ {len(graph.sources)} modules ({summary}), {len(graph.links)} import links; '
          f'{len(layers["allowed_links"])} allow-listed links and '
          f'{len(layers["star_targets_without_all"])} star targets without __all__ still to fix')


if __name__ == '__main__':
    if '--update' in sys.argv[1:]:
        layers, new = update_layers(load_graph(), load_layers())
        write_layers(layers)
        print(f'Updated {os.path.relpath(LAYERS_PATH, REPO_ROOT)}: {len(new)} new module(s) '
              f'{new}; {len(layers["allowed_links"])} allow-listed links.')
        sys.exit(0)
    failed = False
    for test in (
        test_graph_counts_function_local_and_literal_dynamic_imports,
        test_upward_imports_and_cycles_are_reported_unless_allow_listed,
        test_allow_listed_link_that_is_no_longer_needed_must_leave_the_list,
        test_new_and_gone_modules_computed_imports_and_star_targets,
        test_shrink_script_rejects_new_entries,
        test_application_imports_follow_the_layering,
    ):
        try:
            test()
        except AssertionError as error:
            failed = True
            print(f'❌ {test.__name__} failed: {error}')
    sys.exit(1 if failed else 0)
