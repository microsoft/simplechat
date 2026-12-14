# check_names_before_assignment.py
"""Report a name a function reads before it binds that name, when an outer scope binds it too.

Version: 1.0.220
Implemented in: 1.0.220

Python decides at compile time that a name bound anywhere in a function (by assignment,
a for target, an import, a with or except target, a def or a class) is local to the whole
function. A read of that name before its first binding then raises UnboundLocalError, even
when an enclosing function or the module binds the same name: the outer value is never
read. In run 24 this ended NASA-02 turn 3 with no reply: `frames()` in
route_backend_user_input.py read the enclosing `frame` and, further down, bound `frame` as
a loop variable.

The rule is pyflakes' and ruff's F823, with the standard library only, so CI installs
nothing. A function's read is reported when it comes before every binding of the name in
that function (by source position) and the name is bound in an enclosing function or at
module level. Names declared global or nonlocal are not local and are skipped. Class bodies,
comprehensions and lambdas are their own scopes; the reads and bindings inside them are not
the function's.

Usage (from the repository root):

    python scripts/check_names_before_assignment.py [paths ...]

With no paths it scans application/single_app, scripts, functional_tests and ui_tests.
Exits 1 and prints one GitHub error annotation per finding.
"""

import argparse
import ast
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATHS = ("application/single_app", "scripts", "functional_tests", "ui_tests")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
SKIPPED_DIRECTORIES = {"__pycache__", "node_modules", ".venv", "venv", ".git"}


def scope_nodes(scope):
    """The nodes that belong to ``scope``, without those of a nested scope.

    A nested def or class belongs to this scope by its name, decorators, defaults and
    annotations, which run here. A comprehension's first iterable runs here too.
    """
    pending = []
    if isinstance(scope, FUNCTIONS):
        pending.extend(scope.body if isinstance(scope.body, list) else [scope.body])
    else:
        pending.extend(scope.body)
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, DEFINITIONS):
            pending.extend(node.decorator_list)
            if isinstance(node, ast.ClassDef):
                pending.extend(node.bases)
                pending.extend(keyword.value for keyword in node.keywords)
            else:
                pending.extend(default for default in node.args.defaults)
                pending.extend(default for default in node.args.kw_defaults if default is not None)
            continue
        if isinstance(node, ast.Lambda):
            pending.extend(node.args.defaults)
            pending.extend(default for default in node.args.kw_defaults if default is not None)
            continue
        if isinstance(node, COMPREHENSIONS):
            pending.append(node.generators[0].iter)
            continue
        pending.extend(ast.iter_child_nodes(node))


def nested_scopes(scope):
    """The scopes directly inside ``scope``."""
    for node in scope_nodes(scope):
        if isinstance(node, FUNCTIONS + (ast.ClassDef,)):
            yield node
        elif isinstance(node, COMPREHENSIONS):
            # A comprehension is a scope; functions inside it close over the function.
            for inner in ast.walk(node):
                if inner is not node and isinstance(inner, FUNCTIONS + (ast.ClassDef,)):
                    yield inner


def bound_names(scope):
    """``{name: first binding position}`` and the names declared global or nonlocal."""
    first, declared = {}, set()

    def bind(name, node):
        position = (node.lineno, node.col_offset)
        if name not in first or position < first[name]:
            first[name] = position

    if isinstance(scope, FUNCTIONS):
        arguments = scope.args
        for argument in arguments.posonlyargs + arguments.args + arguments.kwonlyargs:
            first[argument.arg] = (0, 0)
        for argument in (arguments.vararg, arguments.kwarg):
            if argument is not None:
                first[argument.arg] = (0, 0)
    for node in scope_nodes(scope):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bind(node.id, node)
        elif isinstance(node, DEFINITIONS):
            bind(node.name, node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name != "*":
                    bind((alias.asname or alias.name).split(".")[0], node)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bind(node.name, node)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bind(node.name, node)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bind(node.rest, node)
    return first, declared


def findings_in_source(source, path="<source>"):
    """``(path, line, column, name, bound_at)`` for every read before its function binds it."""
    tree = ast.parse(source)
    found = []

    def check(scope, outer):
        first, declared = bound_names(scope)
        if isinstance(scope, FUNCTIONS):
            for node in scope_nodes(scope):
                if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
                    continue
                name = node.id
                if name in declared or name not in first or name not in outer:
                    continue
                if (node.lineno, node.col_offset) < first[name]:
                    found.append((path, node.lineno, node.col_offset + 1, name, first[name][0]))
        # A class body's names are not visible to the functions inside it.
        visible = outer if isinstance(scope, ast.ClassDef) else outer | (set(first) - declared)
        for inner in nested_scopes(scope):
            check(inner, visible)

    check(tree, set())
    return sorted(found)


def python_files(paths):
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute():
            path = REPO_ROOT / path
        if path.is_file():
            yield path
            continue
        for candidate in sorted(path.rglob("*.py")):
            if not SKIPPED_DIRECTORIES.intersection(candidate.relative_to(path).parts):
                yield candidate


def relative(path):
    try:
        return Path(path).relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("paths", nargs="*", default=list(DEFAULT_PATHS))
    arguments = parser.parse_args(argv)
    findings = []
    for path in python_files(arguments.paths):
        try:
            source = path.read_text(encoding="utf-8-sig")
            findings.extend(findings_in_source(source, relative(path)))
        except SyntaxError:
            # The syntax check reports these; this check reads only files that parse.
            continue
    for path, line, column, name, bound_at in findings:
        print(
            f"::error file={path},line={line},col={column}::'{name}' is read before this function "
            f"binds it (line {bound_at}); Python treats it as local, so this read raises UnboundLocalError."
        )
    if findings:
        print(f"{len(findings)} name(s) read before assignment.")
        return 1
    print("No name is read before its function binds it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
