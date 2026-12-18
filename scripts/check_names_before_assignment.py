# check_names_before_assignment.py
"""Report a name read where nothing Python will look binds it.

Version: 1.0.290
Implemented in: 1.0.220 (reads before an assignment that an outer scope shadows);
1.0.290 (every read before a function's own binding, and module globals nothing binds)

Two rules, with the standard library only, so CI installs nothing.

1. A local read before anything in its function binds it (UnboundLocalError). Python
   decides at compile time that a name bound anywhere in a function (by assignment, a for
   target, an import, a with or except target, a def, a class or ``:=``) is local to the
   whole function. A read of it that runs before every binding fails, whether or not an
   outer scope also has the name. "Before" follows evaluation order, not source position:
   ``x if (name := f()) else y`` runs the condition first, an assignment runs its value
   before its targets, and a for loop evaluates its iterable before binding its target. A
   value carried from one loop pass to the next is read before it is bound on the first
   pass, so it is reported; set it before the loop. Names declared global or nonlocal are
   not local. Lambda and nested function bodies run later and are their own scopes; so are
   class bodies, and generator expressions past their first iterable. A list, set or dict
   comprehension runs where it stands, so its reads of the function's names count.

2. A module global nothing binds (NameError). The compiler's own scoping (``symtable``)
   gives every name a module reads as a global, from module level or from inside a
   function or class. Each must be bound by the module (assigned, imported, defined or
   assigned under ``global``), exported by one of its star imports, or be a builtin.
   ``from x import *`` is resolved from source, never by importing: the target's
   ``__all__``, or its public names when it has none, followed through chains of star
   imports. A star import whose target is not in the repository, or whose ``__all__`` is
   not a literal, cannot be resolved; it is reported, and the names of that module are not
   checked until it is fixed.

Run 24 NASA-02 turn 3 (rule 1, 1.0.220) and the group workflow deletion, workflow runner,
backup retry, MCP probe and default global agent failures (1.0.281 and 1.0.285 to 1.0.289) are the
cases these rules stop.

Usage (from the repository root):

    python scripts/check_names_before_assignment.py [paths ...]

With no paths it scans application/single_app, scripts, deployers, functional_tests and
ui_tests. Exits 1 and prints one GitHub error annotation per finding.
"""

import argparse
import ast
import builtins
import os
import symtable
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import NamedTuple


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
DEFAULT_PATHS = ("application/single_app", "scripts", "deployers", "functional_tests", "ui_tests")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
SKIPPED_DIRECTORIES = {"__pycache__", "node_modules", ".venv", "venv", ".git"}
# Names every module or class body has without binding them.
IMPLICIT_GLOBALS = frozenset(dir(builtins)) | {
    "__annotations__", "__builtins__", "__cached__", "__class__", "__doc__", "__file__",
    "__loader__", "__module__", "__name__", "__package__", "__path__", "__qualname__", "__spec__",
}

READ, BIND, DECLARE, OUTER = "read", "bind", "declare", "outer"


class Finding(NamedTuple):
    path: str
    line: int
    column: int
    name: str
    message: str


# --- Rule 1: a local read before its function binds it -------------------------------


def _target_names(target):
    return {node.id for node in ast.walk(target) if isinstance(node, ast.Name)}


def _children(node, shadow):
    """What evaluating ``node`` does next, in order: nodes to expand and events.

    ``shadow`` holds the names of the comprehensions ``node`` sits in; they are the
    comprehension's own, not the function's.
    """

    def nodes(*items):
        return [(item, shadow) for item in items if item is not None]

    def event(kind, name, at):
        return ((kind, name, at), shadow)

    if isinstance(node, ast.Name):
        if node.id in shadow:
            return []
        return [event(READ if isinstance(node.ctx, ast.Load) else BIND, node.id, node)]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        arguments = node.args
        return nodes(*node.decorator_list, *arguments.defaults, *arguments.kw_defaults) + [
            event(BIND, node.name, node)
        ]
    if isinstance(node, ast.Lambda):
        return nodes(*node.args.defaults, *node.args.kw_defaults)
    if isinstance(node, ast.ClassDef):
        return nodes(*node.decorator_list, *node.bases, *(keyword.value for keyword in node.keywords)) + [
            event(BIND, node.name, node)
        ]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return [event(OUTER, name, node) for name in node.names]
    if isinstance(node, ast.Assign):
        return nodes(node.value, *node.targets)
    if isinstance(node, ast.AugAssign):
        target = node.target
        if isinstance(target, ast.Name):
            return [event(READ, target.id, target)] + nodes(node.value) + [event(BIND, target.id, target)]
        return nodes(target, node.value)
    if isinstance(node, ast.AnnAssign):
        # A function never evaluates a local variable's annotation.
        if node.value is None:
            if isinstance(node.target, ast.Name):
                return [event(DECLARE, node.target.id, node.target)]
            return nodes(node.target)
        return nodes(node.value, node.target)
    if isinstance(node, ast.NamedExpr):
        # Even inside a comprehension, := binds in the enclosing function.
        return nodes(node.value) + [((BIND, node.target.id, node.target), shadow)]
    if isinstance(node, ast.IfExp):
        return nodes(node.test, node.body, node.orelse)
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return nodes(node.iter, node.target, *node.body, *node.orelse)
    if isinstance(node, COMPREHENSIONS):
        first = node.generators[0]
        if isinstance(node, ast.GeneratorExp):
            # Everything past the first iterable runs when the generator is consumed.
            return nodes(first.iter)
        inner = set(shadow)
        parts = []
        for index, generator in enumerate(node.generators):
            parts.append((generator.iter, shadow if index == 0 else frozenset(inner)))
            inner |= _target_names(generator.target)
            parts.extend((condition, frozenset(inner)) for condition in generator.ifs)
        results = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        parts.extend((result, frozenset(inner)) for result in results)
        return parts
    if isinstance(node, ast.ExceptHandler):
        bound = [event(BIND, node.name, node)] if node.name else []
        return nodes(node.type) + bound + nodes(*node.body)
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [
            event(BIND, (alias.asname or alias.name).split(".")[0], node)
            for alias in node.names if alias.name != "*"
        ]
    if isinstance(node, ast.MatchAs):
        return nodes(node.pattern) + ([event(BIND, node.name, node)] if node.name else [])
    if isinstance(node, ast.MatchStar):
        return [event(BIND, node.name, node)] if node.name else []
    if isinstance(node, ast.MatchMapping):
        return nodes(*node.keys, *node.patterns) + ([event(BIND, node.rest, node)] if node.rest else [])
    if sys.version_info >= (3, 12) and isinstance(node, ast.TypeAlias):
        # The alias's value is evaluated lazily.
        return nodes(node.name)
    return nodes(*ast.iter_child_nodes(node))


def evaluation_events(function):
    """``(kind, name, node)`` for the function's own reads and bindings, in evaluation order."""
    arguments = function.args
    events = [
        (BIND, argument.arg, function)
        for argument in (
            arguments.posonlyargs + arguments.args + arguments.kwonlyargs
            + [argument for argument in (arguments.vararg, arguments.kwarg) if argument is not None]
        )
    ]
    body = function.body if isinstance(function.body, list) else [function.body]
    stack = [(statement, frozenset()) for statement in reversed(body)]
    while stack:
        item, shadow = stack.pop()
        if isinstance(item, tuple):
            events.append(item)
            continue
        stack.extend(reversed(_children(item, shadow)))
    return events


def function_locals(events):
    """The names a function's events make local, and those it declares global or nonlocal."""
    outer = {name for kind, name, _node in events if kind == OUTER}
    local = {name for kind, name, _node in events if kind in (BIND, DECLARE)} - outer
    return local, outer


def local_findings(tree, path="<source>"):
    """Rule 1 for every function and lambda in ``tree``."""
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, FUNCTIONS):
            continue
        events = evaluation_events(function)
        local, _outer = function_locals(events)
        first_line = {}
        for kind, name, node in events:
            if kind in (BIND, DECLARE) and name not in first_line:
                first_line[name] = node.lineno
        bound = set()
        for kind, name, node in events:
            if kind == BIND:
                bound.add(name)
            elif kind == READ and name in local and name not in bound:
                found.append(Finding(
                    path, node.lineno, node.col_offset + 1, name,
                    f"'{name}' is read before this function binds it (line {first_line[name]}); "
                    "Python treats it as local, so this read raises UnboundLocalError.",
                ))
    return sorted(found)


def findings_in_source(source, path="<source>"):
    """Rule 1 for one module's source."""
    return local_findings(ast.parse(source), path)


# --- Rule 2: a module global nothing binds --------------------------------------------


def _literal_names(value):
    try:
        names = ast.literal_eval(value)
    except ValueError:
        return None
    if isinstance(names, str):
        return [names]
    if isinstance(names, (list, tuple)) and all(isinstance(name, str) for name in names):
        return list(names)
    return None


def _declared_all(tree):
    """The module's literal ``__all__``; None when it has none; "unreadable" otherwise."""
    declared = None
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
                names = _literal_names(node.value) if node.value is not None else None
                declared = names if names is not None else "unreadable"
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == "__all__":
            names = _literal_names(node.value)
            declared = (declared + names) if isinstance(declared, list) and names is not None else "unreadable"
        elif (
            isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == "__all__"
        ):
            call = node.value
            names = _literal_names(call.args[0]) if len(call.args) == 1 and not call.keywords else None
            if call.func.attr in ("extend", "append") and isinstance(declared, list) and names is not None:
                declared = declared + names
            else:
                declared = "unreadable"
    return declared


class Module:
    """What one source file binds, reads as globals and star-imports."""

    def __init__(self, path, source=None, tree=None):
        self.path = path
        self.source = source if source is not None else path.read_text(encoding="utf-8-sig")
        self.tree = tree if tree is not None else ast.parse(self.source)
        self.stars = [
            node for node in self.tree.body
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)
        ]
        self.all = _declared_all(self.tree)
        self.defined = set()
        self.global_reads = set()
        top = symtable.symtable(self.source, str(path), "exec")
        for symbol in top.get_symbols():
            if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace():
                self.defined.add(symbol.get_name())
            if symbol.is_referenced():
                self.global_reads.add(symbol.get_name())
        pending = list(top.get_children())
        while pending:
            table = pending.pop()
            pending.extend(table.get_children())
            for symbol in table.get_symbols():
                if not symbol.is_global():
                    continue
                if symbol.is_declared_global() and (symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()):
                    self.defined.add(symbol.get_name())
                if symbol.is_referenced():
                    self.global_reads.add(symbol.get_name())


class Project:
    """Resolves star imports from source; one per process, caching every module it reads."""

    def __init__(self, repo_root=REPO_ROOT, app_root=APP_ROOT):
        self.repo_root = Path(repo_root).resolve()
        self.app_root = Path(app_root).resolve()
        self.modules = {}
        self.exported = {}

    def module(self, path):
        path = path.resolve()
        if path not in self.modules:
            try:
                self.modules[path] = Module(path)
            except (SyntaxError, ValueError, UnicodeDecodeError, OSError):
                self.modules[path] = None
        return self.modules[path]

    def locate(self, module, star):
        """The file ``star`` imports from, or None when it is not in the repository."""
        parts = star.module.split(".") if star.module else []
        if star.level:
            base = module.path.parent
            for _ in range(star.level - 1):
                base = base.parent
            roots = [base]
        else:
            roots = [module.path.parent, self.app_root, self.repo_root]
        for root in roots:
            candidate = root.joinpath(*parts)
            for path in (candidate.with_name(candidate.name + ".py") if parts else None, candidate / "__init__.py"):
                if path is not None and path.is_file() and self.repo_root in path.resolve().parents:
                    return path
        return None

    def namespace(self, module, seen=()):
        """``(names, problems)``: the module's globals after its star imports.

        ``problems`` are ``(module, star, reason)`` for star imports in the chain that cannot
        be resolved from source.
        """
        names = set(module.defined)
        problems = []
        for star in module.stars:
            target_path = self.locate(module, star)
            target = self.module(target_path) if target_path is not None else None
            if target is None:
                problems.append((module, star, "its module is not in the repository"))
                continue
            if target.path in seen or target.path == module.path:
                continue
            exported, inner = self.exports(target, seen + (module.path,))
            names |= exported
            problems.extend(inner)
        return names, problems

    def exports(self, module, seen=()):
        if module.path in self.exported:
            return self.exported[module.path]
        if module.all == "unreadable":
            result = (set(), [(module, None, "its __all__ is not a literal list of names")])
        elif isinstance(module.all, list):
            result = (set(module.all), [])
        else:
            names, problems = self.namespace(module, seen)
            result = ({name for name in names if not name.startswith("_")}, problems)
        self.exported[module.path] = result
        return result

    def global_findings(self, module, path_label=None):
        """Rule 2 for one module, plus any star import it cannot resolve."""
        path_label = path_label or relative(module.path)
        names, problems = self.namespace(module)
        found = []
        for owner, star, reason in problems:
            if owner is module:
                line, column = star.lineno, star.col_offset + 1
                target = "." * star.level + (star.module or "")
                message = f"'from {target} import *' cannot be resolved from source: {reason}."
            else:
                origin = relative(owner.path)
                line, column = 1, 1
                message = f"a star import here reaches {origin}, which cannot be resolved from source: {reason}."
                for own in module.stars:
                    line, column = own.lineno, own.col_offset + 1
                    break
            found.append(Finding(path_label, line, column, "*", message + " Its names cannot be checked."))
        if problems:
            return sorted(set(found))
        missing = module.global_reads - names - IMPLICIT_GLOBALS
        if not missing:
            return []
        reads = global_read_nodes(module.tree, missing)
        for name in sorted(missing):
            lines = reads.get(name) or [(1, 0)]
            for line, column in lines:
                found.append(Finding(
                    path_label, line, column + 1, name,
                    f"'{name}' is read as a module global, but nothing binds it: the module does not "
                    "define or import it, no star import exports it and it is not a builtin, so this "
                    "read raises NameError.",
                ))
        return sorted(found)


def _class_bound(node):
    bound = set()
    for statement in node.body:
        stack = [statement]
        while stack:
            item = stack.pop()
            if isinstance(item, ast.Name) and not isinstance(item.ctx, ast.Load):
                bound.add(item.id)
            elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(item.name)
            elif isinstance(item, (ast.Import, ast.ImportFrom)):
                bound.update((alias.asname or alias.name).split(".")[0] for alias in item.names)
            elif not isinstance(item, FUNCTIONS + COMPREHENSIONS):
                stack.extend(ast.iter_child_nodes(item))
    return bound


def global_read_nodes(tree, names):
    """``{name: [(line, column)]}`` for the reads of ``names`` that resolve to module globals."""
    found = {}
    # (node, names enclosing functions bind, names only this scope binds: a class body or
    # a comprehension).
    stack = [(tree, frozenset(), frozenset())]
    while stack:
        node, inherited, here = stack.pop()
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id in names and node.id not in inherited and node.id not in here:
                found.setdefault(node.id, []).append((node.lineno, node.col_offset))
            continue
        if isinstance(node, FUNCTIONS):
            arguments = node.args
            outside = list(node.decorator_list) if not isinstance(node, ast.Lambda) else []
            outside += [default for default in arguments.defaults + arguments.kw_defaults if default is not None]
            stack.extend((item, inherited, here) for item in outside)
            local, _outer = function_locals(evaluation_events(node))
            inner = inherited | frozenset(local)
            body = node.body if isinstance(node.body, list) else [node.body]
            stack.extend((item, inner, frozenset()) for item in body)
            continue
        if isinstance(node, ast.ClassDef):
            outside = node.decorator_list + node.bases + [keyword.value for keyword in node.keywords]
            stack.extend((item, inherited, here) for item in outside)
            stack.extend((item, inherited, frozenset(_class_bound(node))) for item in node.body)
            continue
        if isinstance(node, COMPREHENSIONS):
            inner = set()
            for index, generator in enumerate(node.generators):
                stack.append((generator.iter, inherited, here if index == 0 else frozenset(inner)))
                inner |= _target_names(generator.target)
                stack.extend((condition, inherited, frozenset(inner)) for condition in generator.ifs)
            results = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            stack.extend((result, inherited, frozenset(inner)) for result in results)
            continue
        stack.extend((child, inherited, here) for child in ast.iter_child_nodes(node))
    return {name: sorted(set(lines)) for name, lines in found.items()}


# --- Running ------------------------------------------------------------------------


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
        return Path(path).resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


_PROJECT = None


def check_file(path):
    """Both rules for one file; files that do not parse are left to the syntax check."""
    global _PROJECT
    if _PROJECT is None:
        _PROJECT = Project()
    path = Path(path).resolve()
    module = _PROJECT.module(path)
    if module is None:
        return []
    label = relative(path)
    return local_findings(module.tree, label) + _PROJECT.global_findings(module, label)


def check_files(paths, jobs=None):
    files = [str(path) for path in python_files(paths)]
    jobs = jobs or min(8, os.cpu_count() or 1)
    if jobs <= 1 or len(files) < 50:
        results = [check_file(path) for path in files]
    else:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(check_file, files, chunksize=16))
    return len(files), sorted(finding for found in results for finding in found)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", default=list(DEFAULT_PATHS))
    parser.add_argument("--jobs", type=int, default=None, help="worker processes (default: CPUs, at most 8)")
    arguments = parser.parse_args(argv)
    started = time.monotonic()
    count, findings = check_files(arguments.paths, arguments.jobs)
    for finding in findings:
        print(f"::error file={finding.path},line={finding.line},col={finding.column}::{finding.message}")
    elapsed = time.monotonic() - started
    if findings:
        print(f"{len(findings)} finding(s) in {count} file(s), {elapsed:.1f}s.")
        return 1
    print(f"No unbound name in {count} file(s), {elapsed:.1f}s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
