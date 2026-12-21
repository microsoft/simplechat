# select_tests.py
"""Choose the Python functional test files a change can affect.

Version: 0.261.531
Implemented in: 0.261.496
Test files that import a changed test file selected in: 0.261.499
Helper code, module objects and uses inside the changed module followed in: 0.261.530
Decorators counted as part of a definition in: 0.261.531
The import layering guard runs on every pull request from: 1.0.214
Every test that lists a folder runs on every pull request from: 1.0.234

Pull requests into Development run only these files; pull requests into Staging
and main run every file (see docs/contributing/testing.md, "Test plan").

Usage (from the repository root):

    python scripts/select_tests.py --base origin/Development
    python scripts/select_tests.py --base origin/Development --output selected.txt
    python scripts/select_tests.py --changed application/single_app/functions_documents.py

The output is either the word ``all`` or one test file name per line. A file is
selected when it:

- changed itself, or has an entry that changed in ``known_failures.txt``;
- imports a changed test file (``from test_x import fixture``), or a test file
  that imports one, at any depth: shared fixtures live in test files too;
- names a changed module in ``functional_tests/test_support/``, or a support
  module that names one, at any depth;
- depends on an affected application module. A changed module in
  ``application/single_app/`` is affected. Its affected names are the top-level
  functions, classes and assignments whose source differs from the base (the
  decorators of a function or class are part of its source), and
  the module's own definitions that use them, at any depth: a function that
  builds its prompt from a changed constant is affected with it. Each module
  that imports an affected one (``import x``, ``from x import``,
  ``import_module("x")``) and uses one of its affected names is affected too,
  through its definitions that use them, and so on through the import graph. A
  version bump in ``config.py`` therefore selects the tests of code that reads
  ``VERSION``, not of every module that imports ``config``.

  A test depends on an affected module when it refers to it and uses one of its
  affected names (or the module changed as a whole). It refers to a module in its
  own text (imports, the quoted name, ``execute_functions("x.py")``, the path)
  or through the helper code it can run: the definitions it imports from other
  test files and from ``test_support``, what those use, and so on (see
  ``Helpers``). The non-Python scripts in ``test_support`` it runs (a Node
  probe it names by file name) count as its own text (see ``SupportScripts``). It uses a name in its own text, alone or after a dot
  (``planner.plan_request``), or through that helper code;
- names a changed non-Python file (a template, script, stylesheet or V2 UI
  source) by its file name;
- lists a folder (``os.walk``, ``Path.rglob`` and the like), in its own code, in
  the helper code it can run or in a script of ``scripts/`` that either one
  imports or names: it reads whatever files it finds, so it names no module and
  any change can break it (see ``FolderListings``);
- or is in ``ALWAYS_RUN``.

Every file is selected (``all``) when a change touches the test infrastructure
in ``FULL_SUITE_PATHS``, since that can affect any test.
"""

import argparse
import ast
import functools
import json
import re
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
FUNCTIONAL = REPO_ROOT / "functional_tests"
SUPPORT = FUNCTIONAL / "test_support"
APP = REPO_ROOT / "application" / "single_app"
KNOWN_FAILURES = "functional_tests/known_failures.txt"

# Changes here can change the result of any test.
FULL_SUITE_PATHS = (
    ".github/workflows/functional-test-suite.yml",
    "application/single_app/requirements.txt",
    "application/single_app/requirements.lock.txt",
    "docker-customization/requirements-build.lock.txt",
    "functional_tests/conftest.py",
    "functional_tests/test_support/__init__.py",
    "functional_tests/test_support/known_failures.py",
    "functional_tests/test_support/known_failures_list.py",
    "pytest.ini",
    "requirements-dev.txt",
    "scripts/run_tests.py",
    "scripts/select_tests.py",
)
# Runs on every pull request: it checks the CI runner and the selection itself.
# A test that scans the repository needs no entry here: the selector finds it from
# its code (see FolderListings).
ALWAYS_RUN = ("test_functional_suite_ci_runner.py",)


def changed_paths(base, head="HEAD"):
    """Paths changed between the merge base of ``base`` and ``head``, with ``/`` separators."""
    output = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    return [line.strip() for line in output.splitlines() if line.strip()]


def merge_base(base, head="HEAD"):
    return subprocess.run(
        ["git", "merge-base", base, head], cwd=REPO_ROOT, check=True,
        capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip()


def file_at(commit, path):
    """A file's text at ``commit``, or ``None`` if it did not exist there."""
    result = subprocess.run(
        ["git", "show", f"{commit}:{path}"], cwd=REPO_ROOT, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    return result.stdout if result.returncode == 0 else None


def changed_known_failure_files(base, head="HEAD"):
    """Test files whose known-failures entries were added, removed or edited."""
    output = subprocess.run(
        ["git", "diff", "--unified=0", f"{base}...{head}", "--", KNOWN_FAILURES],
        cwd=REPO_ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    return known_failure_files_in_diff(output)


def known_failure_files_in_diff(diff_text):
    names = set()
    for line in diff_text.splitlines():
        if line[:1] not in "+-" or line.startswith(("+++", "---")):
            continue
        entry = line[1:].split("#", 1)[0].strip()
        if entry:
            names.add(entry.partition("::")[0])
    return names


def app_module_name(path):
    """``application/single_app/a/b.py`` -> ``a.b``; ``a/__init__.py`` -> ``a``."""
    parts = list(Path(path).relative_to(APP).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def app_modules():
    """``{module name: path}`` for the application's Python modules."""
    modules = {}
    for path in APP.rglob("*.py"):
        if "__pycache__" in path.parts or "node_modules" in path.parts:
            continue
        name = app_module_name(path)
        if name:
            modules[name] = path
    return modules


@functools.lru_cache(maxsize=8)
def parsed(source):
    """The syntax tree of ``source``, or ``None``. Only the last few are kept: a
    helper file's imports and definitions are read one after the other."""
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


@functools.lru_cache(maxsize=None)
def imports(source):
    """Every import in ``source``, lazy ones included, as ``(module, name, local, level)``.

    ``name`` is ``None`` when the module itself is bound, and ``local`` is the name
    it is bound to: ``import a.b as c`` -> ``("a.b", None, "c", 0)``;
    ``from a import b as c`` -> ``("a", "b", "c", 0)``; ``import_module("a")`` ->
    ``("a", None, None, 0)``. ``level`` counts the dots of a relative import.
    """
    tree = parsed(source)
    if tree is None:
        return ()
    found = [(name, None, None, 0) for name in IMPORT_MODULE_CALL.findall(source)]
    # Imports are statements: only statement lists are walked, which is several
    # times faster than visiting every expression of every file.
    pending = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Import):
            found += [(alias.name, None, alias.asname or alias.name, 0) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            found += [(node.module or "", alias.name, alias.asname or alias.name, node.level)
                      for alias in node.names]
        else:
            for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                pending.extend(getattr(node, field, ()))
    return tuple(found)


IMPORT_MODULE_CALL = re.compile(r"\bimport_module\(\s*[\"']([\w.]+)[\"']")


def imported_names(source):
    """Module names a source file imports, including lazy and ``import_module`` imports."""
    names = set()
    for module, name, _local, level in imports(source):
        if level or not module:
            continue
        names.add(module)
        if name:
            names.add(f"{module}.{name}")
    return names


def test_importers(stems, tests):
    """Test files that import one of the test modules ``stems``, directly or through each other."""
    imported = {path.name: {name.split(".")[0] for name in imported_names(read(path))} for path in tests}
    reached, frontier = set(stems), set(stems)
    while frontier:
        found = {Path(name).stem for name, names in imported.items()
                 if Path(name).stem not in reached and names & frontier}
        reached |= found
        frontier = found
    return {f"{stem}.py" for stem in reached - set(stems)}


def app_importers(modules):
    """``{module: set of application modules that import it}``."""
    importers = {name: set() for name in modules}
    for name, path in modules.items():
        for imported in imported_names(read(path)):
            # "from pkg import mod" names pkg.mod; "import pkg.mod" also loads pkg.
            candidates = {imported}
            parts = imported.split(".")
            candidates.update(".".join(parts[:i]) for i in range(1, len(parts)))
            for candidate in candidates:
                if candidate in importers and candidate != name:
                    importers[candidate].add(name)
    return importers


# A changed statement that defines no name (an if block at module level, a call):
# everything in the module counts as changed.
WHOLE_MODULE = "*"


@functools.lru_cache(maxsize=None)
def top_level_sources(source):
    """``{name: source of the statements that define it}`` for a module's top level.

    Imports and the docstring are skipped. Statements that define no name are
    collected under ``WHOLE_MODULE``. A decorated function or class starts at its
    first decorator (``first_line``). Returns ``None`` when the source does not parse.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    sources = {}
    lines = source.splitlines()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)]
        else:
            names = []
        # Slicing the lines once is linear; ast.get_source_segment re-splits the
        # whole file for every statement.
        segment = "\n".join(lines[first_line(node) - 1:node.end_lineno])
        for name in names or [WHOLE_MODULE]:
            sources[name] = sources.get(name, "") + segment + "\n"
    return sources


def first_line(node):
    """The line a statement's source starts on: its first decorator, if it has any.

    ``node.lineno`` of a decorated function or class is the ``def``/``class`` line.
    The decorators are part of the definition: they run when the module is
    imported, and what they return is what the name is bound to.
    """
    return min([node.lineno] + [decorator.lineno for decorator in getattr(node, "decorator_list", ())])


def changed_names(old_source, new_source):
    """Top-level names whose definition differs; ``{WHOLE_MODULE}`` if that cannot be told."""
    old = top_level_sources(old_source) if old_source is not None else None
    new = top_level_sources(new_source) if new_source is not None else None
    if old is None or new is None:
        return {WHOLE_MODULE}
    names = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
    return {WHOLE_MODULE} if WHOLE_MODULE in names else names


def names_using(source, names, after_dot=False):
    """The top-level names in ``source`` whose definition uses one of ``names``.

    With ``after_dot``, ``module.name`` is a use as well as ``name`` alone.
    """
    words = top_level_words(source)
    if words is None:
        return {WHOLE_MODULE}
    return {name for name, (alone, dotted) in words.items()
            if not alone.isdisjoint(names) or after_dot and not dotted.isdisjoint(names)}


def closed_names(source, names):
    """``names`` plus the module's own definitions that use them, at any depth.

    ``plan()`` calls ``_messages()``, which reads ``PROMPT``: a change to ``PROMPT``
    changes all three, so a test that only calls ``plan()`` is affected.
    """
    words = top_level_words(source) if source is not None else None
    closed = set(names)
    if not words:
        return closed
    frontier = closed
    while frontier and WHOLE_MODULE not in closed:
        frontier = {name for name, (alone, _dotted) in words.items()
                    if name not in closed and not alone.isdisjoint(frontier)}
        closed |= frontier
    return closed


IDENTIFIER = re.compile(r"(?<!\w)[A-Za-z_]\w*")


def words_in(text):
    """``(identifiers that stand alone, identifiers after a dot)`` anywhere in ``text``."""
    alone, dotted = set(), set()
    for match in IDENTIFIER.finditer(text):
        start = match.start()
        (dotted if start and text[start - 1] == "." else alone).add(match.group())
    return frozenset(alone), frozenset(dotted)


@functools.lru_cache(maxsize=None)
def all_words(text):
    """Every identifier in ``text``, alone or after a dot."""
    alone, dotted = words_in(text)
    return alone | dotted


@functools.lru_cache(maxsize=None)
def top_level_words(source):
    """``words_in`` the source of each top-level name; ``None`` when ``source`` does not parse."""
    sources = top_level_sources(source)
    return None if sources is None else {name: words_in(segment) for name, segment in sources.items()}


def importer_names(source, module, names):
    """How an importer of ``module`` writes ``names``: ``(names, also after a dot)``.

    ``from module import a as b`` uses ``a`` as ``b``. A file that holds the module
    itself (``import module``, ``import module as m``, ``import_module("module")``,
    ``from package import module``) uses ``a`` as ``m.a``.
    """
    written, after_dot = set(names), False
    for imported, name, local, level in imports(source):
        if level:
            continue
        if name is None:
            after_dot = after_dot or imported == module or imported.startswith(module + ".")
        elif imported == module:
            if name in names:
                written.add(local)
        elif f"{imported}.{name}" == module:
            after_dot = True
    return written, after_dot


def propagated_names(source, names):
    """The names an importer can be affected through.

    ``WHOLE_MODULE`` (module-level code changed, or the module could not be
    compared) stands for every name the module defines.
    """
    if WHOLE_MODULE not in names:
        return set(names)
    sources = top_level_sources(source) if source is not None else None
    return (set(sources) - {WHOLE_MODULE}) if sources else set()


def affected_modules(changes, modules):
    """Application modules affected by ``{module: changed names}``, following importers.

    In a changed module, the affected names are the changed ones and the module's
    own definitions that use them (``closed_names``). An importer is affected when
    one of its definitions uses an affected name; its affected names are those
    definitions, closed the same way.
    """
    importers = app_importers(modules)
    texts = {}

    def text(name):
        if name not in texts:
            texts[name] = read(modules[name])
        return texts[name]

    affected = {name: closed_names(text(name), names) for name, names in changes.items() if names}
    pending = list(affected)
    while pending:
        module = pending.pop()
        names = propagated_names(text(module), affected[module])
        if not names:
            continue
        for importer in importers.get(module, ()):
            if all_words(text(importer)).isdisjoint(names):
                continue
            uses = names_using(text(importer), *importer_names(text(importer), module, names))
            if not uses:
                continue
            known = affected.setdefault(importer, set())
            uses = closed_names(text(importer), uses - known) - known
            if uses:
                known |= uses
                pending.append(importer)
    return affected


def route_prefixes(source, names):
    """The URL prefixes of the route handlers among ``names`` in ``source``.

    Tests reach a route handler through its URL, not its function name. The prefix
    stops before the first ``<variable>``: ``/api/groups/<group_id>/agents`` ->
    ``/api/groups/``.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    prefixes = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name not in names:
            continue
        for decorator in node.decorator_list:
            if (isinstance(decorator, ast.Call) and getattr(decorator.func, "attr", "") in ROUTE_DECORATORS
                    and decorator.args and isinstance(decorator.args[0], ast.Constant)
                    and isinstance(decorator.args[0].value, str)):
                prefix = decorator.args[0].value.split("<", 1)[0]
                if len(prefix.strip("/")) > 0:
                    prefixes.add(prefix)
    return prefixes


ROUTE_DECORATORS = {"route", "get", "post", "put", "patch", "delete"}


def modules_referred(text, pattern):
    """The application modules ``text`` refers to (see ``module_reference_pattern``)."""
    return {next(group for group in match.groups() if group).replace("/", ".")
            for match in pattern.finditer(text)}


def defined_names(node):
    """The top-level names a statement defines; none for an ``if`` block or a call."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return [n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)]
    return []


# The whole of a string such as "name" or "module.name": getattr, setattr, patch().
DOTTED_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


@functools.lru_cache(maxsize=None)
def helper_code(source):
    """``{name: (text, names read, names resolved)}`` for a helper file's top level.

    Module-level statements, the imports among them, are collected under
    ``WHOLE_MODULE``: importing the file runs them. ``names read`` are the plain
    identifiers and parameters of a definition (a fixture asks for another by
    parameter name). ``names resolved`` are what Python looks up when the
    definition runs: identifiers, attributes (``module.name``), imported names and
    strings that are exactly a name (``setattr(module, "name", ...)``). A name in a
    comment, a docstring or a longer string is not one of them. ``text`` starts at
    the first decorator, like the names, which ``ast.walk`` takes from decorators too.
    """
    tree = parsed(source)
    if tree is None:
        words = all_words(source)
        return {WHOLE_MODULE: (source, words, words)}
    lines = source.splitlines()
    code = {}
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        read_names, resolved = set(), set()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            keys = [WHOLE_MODULE]
        else:
            keys = defined_names(node) or [WHOLE_MODULE]
            for child in ast.walk(node):
                if isinstance(child, ast.Name):
                    read_names.add(child.id)
                    resolved.add(child.id)
                elif isinstance(child, ast.Attribute):
                    resolved.add(child.attr)
                elif isinstance(child, ast.arg):
                    read_names.add(child.arg)
                elif isinstance(child, ast.alias):
                    read_names.add(child.asname or child.name)
                    resolved.add(child.name)
                elif (isinstance(child, ast.Constant) and isinstance(child.value, str)
                      and DOTTED_NAME.fullmatch(child.value)):
                    resolved.update(child.value.split("."))
        text = "\n".join(lines[first_line(node) - 1:node.end_lineno]) + "\n"
        for key in keys:
            entry = code.setdefault(key, ["", set(), set()])
            entry[0] += text
            entry[1] |= read_names
            entry[2] |= resolved
    return {key: (text, frozenset(read_names), frozenset(resolved))
            for key, (text, read_names, resolved) in code.items()}


class Helpers:
    """The helper code each test file can run: what it imports from other test
    files and from ``test_support``, and what that code uses in turn.

    A test reaches the application through this code as well as through its own
    text: ``HarnessEnvironment`` in ``test_support`` loads
    ``functions_orchestration_services``, so a test that builds one depends on that
    module without naming it. Helper code is followed by definition, not by file:
    a test that imports one fixture from a test file depends on that fixture, the
    definitions it uses in its own file and what it imports, at any depth. The
    module-level code of each file on the way counts too.
    """

    def __init__(self):
        # Every Python file under functional_tests, by the name a test imports it with:
        # test_x, test_support.x, route_tests.x.
        self.paths = {}
        for path in FUNCTIONAL.rglob("*.py"):
            parts = path.relative_to(FUNCTIONAL).with_suffix("").parts
            if "__pycache__" not in parts and parts[-1] not in ("__init__", "conftest"):
                self.paths[".".join(parts)] = path
        self._bindings, self._steps, self._reached, self._found, self._evidence = {}, {}, {}, {}, {}

    def bindings(self, path):
        """``({local name: helper definitions}, helpers loaded whole)`` for a file's imports.

        A definition is ``(helper, name)``; the helper as a module is ``(helper, None)``.
        """
        if path not in self._bindings:
            bound, whole = {}, set()
            package = ".".join(path.relative_to(FUNCTIONAL).parts[:-1])
            for module, name, local, level in imports(read(path)):
                if level:  # from .x import y, inside a package such as test_support
                    if level != 1 or not package:
                        continue
                    module = f"{package}.{module}" if module else package
                if name is None:
                    if module not in self.paths:
                        continue
                    if local is None or local == module and "." in module:
                        whole.add(module)  # import_module("test_x"), import test_support.x
                    else:
                        bound.setdefault(local, set()).add((module, None))
                elif module in self.paths:
                    if name == "*":
                        whole.add(module)
                    else:
                        bound.setdefault(local, set()).add((module, name))
                elif f"{module}.{name}" in self.paths:  # from test_support import x
                    bound.setdefault(local, set()).add((f"{module}.{name}", None))
            self._bindings[path] = (bound, whole)
        return self._bindings[path]

    def steps(self, definition):
        """The helper definitions ``definition`` leads to directly."""
        if definition not in self._steps:
            helper, name = definition
            path = self.paths[helper]
            code = helper_code(read(path))
            bound, whole = self.bindings(path)
            if name is None:
                found = {(helper, key) for key in code}
            elif name == WHOLE_MODULE:
                found = {(other, None) for other in whole}
            else:  # a name not defined here was imported and passed on, or defined in a block
                found = set(bound.get(name, ()))
            found.add((helper, WHOLE_MODULE))
            for word in code[name][1] if name in code else ():
                if word in code:
                    found.add((helper, word))
                found |= bound.get(word, set())
            self._steps[definition] = found - {definition}
        return self._steps[definition]

    def reached(self, path):
        """Every helper definition the test file ``path`` can run."""
        if path not in self._reached:
            bound, whole = self.bindings(path)
            pending = [definition for targets in bound.values() for definition in targets]
            pending += [(helper, None) for helper in whole]
            own = ".".join(path.relative_to(FUNCTIONAL).with_suffix("").parts)
            seen = set()
            while pending:
                definition = pending.pop()
                if definition in seen or definition[0] == own:
                    continue
                seen.add(definition)
                pending.extend(self.steps(definition))
            self._reached[path] = frozenset(seen)
        return self._reached[path]

    def evidence(self, path, module_pattern, prefix_pattern):
        """``(application modules referred to, names resolved, route prefixes named)``
        in the helper code ``path`` can run. One selection uses one pair of patterns."""
        reached = self.reached(path)
        if reached not in self._evidence:
            referred, resolved, prefixes = set(), set(), set()
            for definition in reached:
                if definition not in self._found:
                    helper, name = definition
                    text, _read_names, names = helper_code(read(self.paths[helper])).get(name, ("", (), ()))
                    self._found[definition] = (
                        modules_referred(text, module_pattern), names,
                        {match.group(1) for match in prefix_pattern.finditer(text)} if prefix_pattern else (),
                    )
                found = self._found[definition]
                referred.update(found[0])
                resolved.update(found[1])
                prefixes.update(found[2])
            self._evidence[reached] = (referred, resolved, prefixes)
        return self._evidence[reached]


class SupportScripts:
    """The non-Python scripts in ``test_support`` a test runs, read as its own text.

    A test that runs a probe such as ``workflow_handoff_client_probe.mjs`` depends on the
    server modules the probe reads (by quoted name or path) and the names it reads from them,
    exactly as if the test held that text. A script is run when the test, or a script it runs,
    names its file (from 1.0.184). Data files (golden JSON) are not scripts.
    """

    SUFFIXES = (".mjs", ".cjs", ".js", ".ts")

    def __init__(self):
        self.texts = {path.name: read(path) for path in sorted(SUPPORT.iterdir())
                      if path.is_file() and path.suffix in self.SUFFIXES}
        self.pattern = (
            re.compile(rf"(?<![\w.-])({_alternation(self.texts)})(?![\w-])") if self.texts else None
        )
        self._cache = {}

    def run_by(self, text):
        """The script names ``text`` runs, directly or through the scripts it runs."""
        if self.pattern is None:
            return []
        found, pending = [], [text]
        while pending:
            for name in self.pattern.findall(pending.pop()):
                if name not in found:
                    found.append(name)
                    pending.append(self.texts[name])
        return found

    def with_scripts(self, text):
        if text not in self._cache:
            self._cache[text] = "\n".join([text, *(self.texts[name] for name in self.run_by(text))])
        return self._cache[text]


# The standard library's ways to list a folder: functions by module, and pathlib methods.
LISTING_FUNCTIONS = {
    "os": {"walk", "fwalk", "listdir", "scandir"},
    "glob": {"glob", "iglob"},
    "pkgutil": {"iter_modules", "walk_packages"},
}
LISTING_METHODS = {"glob", "rglob", "iterdir", "walk"}
# Every listing call has one of these words in its file: most files need no parsing.
LISTING_WORD = re.compile(
    rf"\b(?:{'|'.join(sorted(LISTING_METHODS.union(*LISTING_FUNCTIONS.values())))})\b")


@functools.lru_cache(maxsize=None)
def folder_listing_names(source):
    """The top-level names of ``source`` whose code lists a folder; ``WHOLE_MODULE``
    for module-level statements.

    A function counts under the name the file imports it with. A method counts on
    anything but an imported module, so ``ast.walk(tree)`` is not a listing.
    """
    tree = parsed(source) if LISTING_WORD.search(source) else None
    if tree is None:
        return frozenset()
    held, functions = {}, set()
    for module, name, local, level in imports(source):
        if level or local is None:
            continue
        if name is None:
            # "import os.path" binds "os".
            held[local.split(".")[0]] = module if local != module else module.split(".")[0]
        elif name in LISTING_FUNCTIONS.get(module, ()):
            functions.add(local)

    def lists(node):
        if not isinstance(node, ast.Call):
            return False
        if isinstance(node.func, ast.Name):
            return node.func.id in functions
        if not isinstance(node.func, ast.Attribute):
            return False
        owner = node.func.value
        if isinstance(owner, ast.Name) and owner.id in held:
            return node.func.attr in LISTING_FUNCTIONS.get(held[owner.id], ())
        return node.func.attr in LISTING_METHODS

    return frozenset(
        name for statement in tree.body if any(lists(node) for node in ast.walk(statement))
        for name in defined_names(statement) or [WHOLE_MODULE])


class FolderListings:
    """Which tests list a folder, and so depend on files they do not name.

    A test that walks ``application/single_app`` and checks every file refers to no
    module, so no application change would select it. It is selected for every change
    instead. The listing may be in the test's own code, in the helper code it can run
    (``Helpers``), or in a script of ``scripts/`` that either one imports or names in
    a string (``"check_turn_ends.py"``, ``"scripts/check_turn_ends.py"``, or the stem
    alone, for a loader). Which folder is listed is not looked at: most tests that
    list one list the repository, and a path built at run time cannot be read from
    the source. A listing made by a child process, or by application code a test
    calls, is not seen.
    """

    def __init__(self, helpers):
        self.helpers = helpers
        texts = {path.stem: read(path) for path in sorted((REPO_ROOT / "scripts").glob("*.py"))}
        self.scripts = {stem for stem, text in texts.items() if folder_listing_names(text)}
        self._pattern()
        frontier = self.scripts
        while frontier:  # a script that runs a listing script lists folders too
            frontier = {stem for stem, text in texts.items()
                        if stem not in self.scripts and self.names_using_script(text)}
            self.scripts = self.scripts | frontier
            self._pattern()
        self._names = {}

    def _pattern(self):
        self.word = re.compile(rf"\b(?:{_alternation(self.scripts)})\b") if self.scripts else None

    def names_using_script(self, source):
        """The top-level names of ``source`` that import or name a listing script."""
        tree = parsed(source) if self.word and self.word.search(source) else None
        if tree is None:
            return frozenset()

        def uses(node):
            if isinstance(node, ast.Import):
                return any(alias.name in self.scripts for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                return not node.level and node.module in self.scripts
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return re.split(r"[\\/]", node.value)[-1].removesuffix(".py") in self.scripts
            return False

        return frozenset(
            name for statement in tree.body if any(uses(node) for node in ast.walk(statement))
            for name in defined_names(statement) or [WHOLE_MODULE])

    def names(self, path):
        """The top-level names of the file at ``path`` that list a folder, themselves or by script."""
        if path not in self._names:
            source = read(path)
            self._names[path] = folder_listing_names(source) | self.names_using_script(source)
        return self._names[path]

    def made_by(self, path):
        """Whether the test file at ``path`` lists a folder."""
        return bool(self.names(path)) or any(
            name in self.names(self.helpers.paths[helper]) for helper, name in self.helpers.reached(path))


def tests_for_modules(affected, modules, tests, helpers):
    """The test files that depend on what changed in the ``affected`` application modules.

    A test depends on a module when its own text or the helper code it can run
    (``Helpers``) refers to the module. Unless all of the module changed, the test
    or that helper code must also use one of the module's affected names, or
    request the URL of an affected route handler: a test that only stubs a module
    (``sys.modules["config"] = ...``) does not depend on what changed in it.

    In the test's own text a name counts wherever it stands as a whole word, alone
    or after a dot (``planner.plan_request``), so a test that asserts on source
    text is found. In helper code it must be a name Python resolves (see
    ``helper_code``): helper code is shared by many tests, and prose that happens
    to hold the word would select all of them.
    """
    module_pattern = module_reference_pattern(set(affected))
    prefixes = {name: route_prefixes(read(modules[name]), names)
                for name, names in affected.items() if name in modules and WHOLE_MODULE not in names}
    every_prefix = set().union(*prefixes.values()) if prefixes else set()
    # Longest first, and looked for at every position: "/api/groups/" also counts
    # inside "/api/groups/agents/".
    prefix_pattern = re.compile(rf"(?=({_alternation(every_prefix)}))") if every_prefix else None
    scripts = SupportScripts()
    selected = set()
    for path in tests:
        text = scripts.with_scripts(read(path))
        referred, resolved, helper_prefixes = helpers.evidence(path, module_pattern, prefix_pattern)
        for name in modules_referred(text, module_pattern) | referred:
            names = affected[name]
            wanted = prefixes.get(name, ())
            if (
                WHOLE_MODULE in names
                or not names.isdisjoint(all_words(text))
                or any(prefix in text for prefix in wanted)
                or not names.isdisjoint(resolved)
                or any(found.startswith(prefix) for prefix in wanted for found in helper_prefixes)
            ):
                selected.add(path.name)
                break
    return selected


def _alternation(words):
    return "|".join(sorted((re.escape(word) for word in words), key=len, reverse=True))


def module_reference_pattern(names):
    """How a test refers to an application module ``a.b``.

    ``import a.b`` / ``from a.b import``, the quoted name ``"a.b"`` (for
    ``import_module`` or ``sys.modules``), or its path ``a/b.py``. A bare word is
    not enough: ``app`` and ``config`` are ordinary words in most tests.
    """
    dotted = _alternation(names)
    paths = _alternation({name.replace(".", "/") for name in names})
    return re.compile(
        rf"\b(?:import|from)\s+({dotted})(?![\w.])"
        rf"|[\"']({dotted})[\"']"
        rf"|(?<![\w.])({paths})\.py\b"
    )


def support_reference_pattern(stems, file_names):
    """How a file refers to a ``test_support`` module or data file.

    ``test_support.x`` (an import, ``import_module`` or a module list), a relative
    ``from .x import`` inside the package, or a quoted data file name such as
    ``"golden.json"``. ``from test_support import x`` is found from the imports.
    """
    parts = []
    if stems:
        parts += [rf"test_support\.(?:{_alternation(stems)})(?!\w)", rf"\bfrom\s+\.(?:{_alternation(stems)})(?!\w)"]
    if file_names:
        parts.append(rf"[\"'/](?:{_alternation(file_names)})[\"']")
    return re.compile("|".join(parts)) if parts else None


def refers_to_support(text, stems, pattern):
    if pattern is not None and pattern.search(text):
        return True
    if not stems or "from test_support import" not in text:
        return False
    imported = imported_names(text)
    return any(f"test_support.{stem}" in imported for stem in stems)


def files_matching(pattern, paths):
    if pattern is None:
        return set()
    return {path for path in paths if pattern.search(read(path))}


_TEXTS = {}


def read(path):
    if path not in _TEXTS:
        _TEXTS[path] = path.read_text(encoding="utf-8", errors="replace")
    return _TEXTS[path]


def select(changed, known_failure_files=(), old_source=None):
    """Return ``"all"`` or the sorted list of test file names to run for ``changed`` paths.

    ``old_source(path)`` returns a file's text before the change, or ``None`` if it
    did not exist. Without it, every name in a changed module counts as changed.
    """
    if any(path in FULL_SUITE_PATHS for path in changed):
        return "all"
    tests = sorted(FUNCTIONAL.glob("test_*.py"))
    test_names = {path.name for path in tests}
    helpers = Helpers()
    listings = FolderListings(helpers)
    selected = set(ALWAYS_RUN) & test_names
    selected |= {path.name for path in tests if listings.made_by(path)}
    selected |= set(known_failure_files) & test_names

    support_stems, support_files_changed, app_changed, file_names = set(), set(), set(), set()
    changed_tests = set()
    modules = None
    for path in changed:
        if path == KNOWN_FAILURES:
            continue
        parts = path.split("/")
        if len(parts) == 2 and parts[0] == "functional_tests" and parts[1] in test_names:
            selected.add(parts[1])
            changed_tests.add(Path(parts[1]).stem)
        elif path.startswith("functional_tests/test_support/"):
            if path.endswith(".py"):
                support_stems.add(Path(path).stem)
            else:
                support_files_changed.add(Path(path).name)
        elif path.startswith("application/single_app/") and path.endswith(".py"):
            if modules is None:
                modules = app_modules()
            app_changed.add(app_module_name(REPO_ROOT / path))
        elif path.startswith("application/"):
            file_names.add(Path(path).name)

    if changed_tests:
        selected |= test_importers(changed_tests, tests)

    if support_stems or support_files_changed:
        # Support modules that use a changed one are changed too, at any depth.
        support_paths = [path for path in SUPPORT.glob("*.py") if path.stem not in support_stems]
        reached, frontier_stems, frontier_files = set(support_stems), set(support_stems), support_files_changed
        while frontier_stems or frontier_files:
            pattern = support_reference_pattern(frontier_stems, frontier_files)
            found = {path.stem for path in support_paths
                     if path.stem not in reached and refers_to_support(read(path), frontier_stems, pattern)}
            reached |= found
            frontier_stems, frontier_files = found, set()
        pattern = support_reference_pattern(reached, support_files_changed)
        selected |= {path.name for path in tests if refers_to_support(read(path), reached, pattern)}

    if app_changed:
        changes = {}
        for name in app_changed:
            if name not in modules:
                continue  # deleted: no importers left to follow; its tests still run
            if old_source is None:
                changes[name] = {WHOLE_MODULE}
            else:
                relative = modules[name].relative_to(REPO_ROOT).as_posix()
                changes[name] = changed_names(
                    old_source(relative), read(modules[name]),
                )
        affected = affected_modules(changes, modules)
        for name in app_changed - set(affected):
            affected[name] = {WHOLE_MODULE}  # deleted, or nothing parsed: every test of it
        selected |= tests_for_modules(affected, modules, tests, helpers)

    if file_names:
        # A template, script or V2 UI source, by its file name.
        pattern = re.compile(rf"(?<![\w.-])(?:{_alternation(file_names)})(?![\w-])")
        selected |= {path.name for path in files_matching(pattern, tests)}
    return sorted(selected)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Choose the functional test files a change can affect.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--base", help="compare HEAD with its merge base with this ref")
    source.add_argument("--changed", nargs="+", help="changed paths, relative to the repository root")
    source.add_argument("--all", action="store_true", help="select every test file")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--output", help="also write the result to this file")
    parser.add_argument("--github-output", help="append the CI shard plan to this file ($GITHUB_OUTPUT)")
    args = parser.parse_args(argv)

    old_source, changed = None, []
    if args.all:
        result = "all"
    else:
        if args.base:
            changed = changed_paths(args.base, args.head)
            known = changed_known_failure_files(args.base, args.head)
            base = merge_base(args.base, args.head)
            old_source = lambda path: file_at(base, path)  # noqa: E731
        else:
            changed, known = [path.replace("\\", "/") for path in args.changed], set()
        result = select(changed, known, old_source)
    lines = ["all"] if result == "all" else result
    text = "".join(f"{line}\n" for line in lines)
    sys.stdout.write(text)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    count = len(list(FUNCTIONAL.glob("test_*.py"))) if result == "all" else len(result)
    if args.github_output:
        shards = shard_count(count)
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write(f"scope={'all' if result == 'all' else 'selected'}\n")
            handle.write(f"files={count}\n")
            handle.write(f"shard_count={shards}\n")
            handle.write(f"shards={json.dumps(list(range(1, shards + 1)))}\n")
    print(("every test file" if result == "all" else f"{count} test files selected")
          + f" ({len(changed)} changed paths)", file=sys.stderr)
    return 0


# CI splits the selected files into shards of about this many files (a full-suite
# shard of roughly 250 files takes about 25 minutes), and never more than MAX_SHARDS.
FILES_PER_SHARD = 100
MAX_SHARDS = 8


def shard_count(file_count):
    return max(1, min(MAX_SHARDS, -(-file_count // FILES_PER_SHARD)))


if __name__ == "__main__":
    sys.exit(main())
