# select_tests.py
"""Choose the Python functional test files a change can affect.

Version: 0.261.499
Implemented in: 0.261.496
Test files that import a changed test file selected in: 0.261.499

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
- names an affected application module. A changed module in
  ``application/single_app/`` is affected. So is each module that imports it
  (``import x``, ``from x import``, ``import_module("x")``) and uses one of the
  names that changed: the top-level functions, classes and assignments whose
  source differs from the base. In such an importer, the changed names are its
  own definitions that use them, and so on at any depth. A version bump in
  ``config.py`` therefore selects the tests of code that reads ``VERSION``, not
  of every module that imports ``config``. "Names" means the module name appears
  as a whole word anywhere in the test file, which covers imports,
  ``execute_functions("x.py")`` and loading a module from its path;
- names a changed non-Python file (a template, script, stylesheet or V2 UI
  source) by its file name;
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
# Run on every pull request: they check the CI runner and the selection itself.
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


def imported_names(source):
    """Module names a source file imports, including lazy and ``import_module`` imports."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif (
            isinstance(node, ast.Call) and node.args
            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
            and getattr(node.func, "attr", getattr(node.func, "id", None)) == "import_module"
        ):
            names.add(node.args[0].value)
    return names


def test_importers(stems, tests):
    """Test files that import one of the test modules ``stems``, directly or through each other."""
    imports = {path.name: {name.split(".")[0] for name in imported_names(read(path))} for path in tests}
    reached, frontier = set(stems), set(stems)
    while frontier:
        found = {Path(name).stem for name, names in imports.items()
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
    collected under ``WHOLE_MODULE``. Returns ``None`` when the source does not parse.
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
        segment = "\n".join(lines[node.lineno - 1:node.end_lineno])
        for name in names or [WHOLE_MODULE]:
            sources[name] = sources.get(name, "") + segment + "\n"
    return sources


def changed_names(old_source, new_source):
    """Top-level names whose definition differs; ``{WHOLE_MODULE}`` if that cannot be told."""
    old = top_level_sources(old_source) if old_source is not None else None
    new = top_level_sources(new_source) if new_source is not None else None
    if old is None or new is None:
        return {WHOLE_MODULE}
    names = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
    return {WHOLE_MODULE} if WHOLE_MODULE in names else names


def names_using(source, names):
    """The top-level names in ``source`` whose definition uses one of ``names``."""
    sources = top_level_sources(source)
    if sources is None:
        return {WHOLE_MODULE}
    pattern = word_pattern(names)
    return {name for name, segment in sources.items() if pattern.search(segment)}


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

    An importer is affected when its text uses one of the changed names; its own
    changed names are then its definitions that use them.
    """
    importers = app_importers(modules)
    texts = {}

    def text(name):
        if name not in texts:
            texts[name] = read(modules[name])
        return texts[name]

    affected = {name: set(names) for name, names in changes.items() if names}
    pending = list(affected)
    while pending:
        module = pending.pop()
        names = propagated_names(text(module), affected[module])
        if not names:
            continue
        pattern = word_pattern(names)
        for importer in importers.get(module, ()):
            if not pattern.search(text(importer)):
                continue
            uses = names_using(text(importer), names)
            if not uses:
                continue
            known = affected.setdefault(importer, set())
            if uses - known:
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


def module_index(tests, module_names):
    """``{module: test paths that refer to it}`` (see ``module_reference_pattern``)."""
    pattern = module_reference_pattern(module_names)
    index = {}
    for path in tests:
        for match in pattern.finditer(read(path)):
            name = next(group for group in match.groups() if group).replace("/", ".")
            index.setdefault(name, set()).add(path)
    return index


def tests_for_module(names, source, referring):
    """The ``referring`` tests that, unless all of the module changed, use a changed name.

    A test that only stubs a module (``sys.modules["config"] = ...``) does not
    depend on what changed in it, so a test is selected when it also names one of
    ``names`` or requests the URL of a changed route handler.
    """
    if WHOLE_MODULE in names:
        return {path.name for path in referring}
    words = word_pattern(names)
    prefixes = route_prefixes(source, names) if source is not None else set()
    return {
        path.name for path in referring
        if words.search(read(path)) or any(prefix in read(path) for prefix in prefixes)
    }


def _alternation(words):
    return "|".join(sorted((re.escape(word) for word in words), key=len, reverse=True))


def word_pattern(words):
    """Any of ``words`` as a whole identifier (not part of a dotted name)."""
    return re.compile(r"(?<![\w.])(?:" + _alternation(words) + r")(?!\w)") if words else None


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
    selected = set(ALWAYS_RUN) & test_names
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
        index = module_index(tests, set(affected))
        for name, names in affected.items():
            source = read(modules[name]) if name in modules else None
            selected |= tests_for_module(names, source, index.get(name, ()))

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
