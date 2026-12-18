# test_names_before_assignment_check.py
"""Functional test for the check of names read where nothing binds them.

Version: 1.0.290
Implemented in: 1.0.220; extended in 1.0.290

Run 24, NASA-02 turn 3: ``frames()`` in route_backend_user_input.py read the enclosing
function's ``frame`` and, further down, bound ``frame`` as a loop variable, so the read raised
UnboundLocalError and the turn ended with no reply. In 1.0.281 and 1.0.285 to 1.0.289, six names the app
read were bound nowhere: ``datetime`` and ``timezone`` in group workflow deletion, ``copy`` and
``resolved_workflow`` in the workflow runner, ``BACKUP_RESOURCE_STATUS_PENDING`` in backup
retry, ``log_event`` in the MCP probe and ``save_settings`` in the default global agent.

This test ensures that scripts/check_names_before_assignment.py reports a local read before
its function binds it (in evaluation order, whether or not an outer scope has the name) and a
module global nothing binds (resolving star imports from source), that it skips what Python
does not make local or global, and that the repository reports nothing.
"""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_names_before_assignment as check  # noqa: E402


def local_names(source):
    """``(line, name)`` for each local read before its function binds it."""
    return [(finding.line, finding.name) for finding in check.findings_in_source(textwrap.dedent(source))]


def write(root, files):
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")


def global_names(root, name, files):
    """``(line, name)`` for each global finding in ``name``, in a repository made of ``files``."""
    write(root, files)
    project = check.Project(repo_root=root, app_root=root / "app")
    module = project.module(root / name)
    return [(finding.line, finding.name) for finding in project.global_findings(module, name)]


# --- Local reads before their function binds them ----------------------------------


def test_the_run24_resume_shape_is_reported():
    """The shape route_backend_user_input.py had on Development at 1.0.218."""
    source = '''
    def _chat_continue(item):
        frame = make_frame()

        def frames():
            try:
                citations = capture(frame)
                yield citations
            except Interaction as error:
                for frame in finish(item, error.event):
                    yield frame
        return frames
    '''
    found = local_names(source)
    assert found == [(7, "frame")]


def test_an_import_inside_the_function_after_the_read_is_reported():
    """The shape agent_orchestrator_groupchat.py had: the module imports asyncio too."""
    source = '''
    import asyncio

    def callback(message):
        if asyncio.iscoroutinefunction(message):
            import asyncio
            asyncio.create_task(message())
    '''
    found = local_names(source)
    assert found == [(5, "asyncio")]


def test_a_read_before_binding_is_reported_when_no_outer_scope_has_the_name():
    """The resolved_workflow shape: nothing outside the function binds the name."""
    source = '''
    def run(tasks):
        for task in tasks:
            if task.done:
                action = resolved_workflow.get("action")
                continue
            resolved_workflow = prepare(task)
    '''
    found = local_names(source)
    assert found == [(5, "resolved_workflow")]


def test_a_value_carried_from_one_loop_pass_to_the_next_is_reported():
    source = '''
    def changes(values):
        for value in values:
            if value != previous:
                yield value
            previous = value
    '''
    found = local_names(source)
    assert found == [(4, "previous")]


def test_assignment_and_augmented_assignment_read_before_they_bind():
    source = '''
    def f():
        total = total + 1

    def g():
        count += 1
    '''
    found = local_names(source)
    assert found == [(3, "total"), (6, "count")]


def test_a_comprehension_reads_the_function_names_where_it_stands():
    source = '''
    def f(rows):
        doubled = [row * factor for row in rows]
        factor = 2
        return doubled
    '''
    found = local_names(source)
    assert found == [(3, "factor")]


def test_a_class_method_does_not_see_the_class_body():
    source = '''
    class C:
        x = 1

        def f(self):
            print(x)
            x = 2
    '''
    found = local_names(source)
    assert found == [(6, "x")]


@pytest.mark.parametrize("source", [
    # Bound before it is read.
    "x = 1\ndef f():\n    x = 2\n    return x\n",
    # The condition of a conditional expression runs before its body.
    "def f(data):\n    return name.upper() if (name := data.get('name')) else None\n",
    "def f(a, b):\n    return x if (x := a) else (b if (y := b) else y)\n",
    # An assignment's value runs before its targets; a for loop's iterable before its target.
    "def f():\n    items = [1]\n    for item in items:\n        pass\n    return item\n",
    # Declared global or nonlocal: not local.
    "x = 1\ndef f():\n    global x\n    print(x)\n    x = 2\n",
    "def f():\n    x = 1\n    def g():\n        nonlocal x\n        print(x)\n        x = 2\n",
    # A nested function's binding is its own, and its body runs later.
    "x = 1\ndef f():\n    print(x)\n    def g():\n        x = 2\n",
    "def f():\n    def g():\n        return later\n    later = 1\n    return g\n",
    "def f():\n    callback = lambda: later\n    later = 1\n    return callback\n",
    # A comprehension variable is the comprehension's own.
    "x = 1\ndef f():\n    print(x)\n    return [x for x in range(3)]\n",
    "def f(rows):\n    return {key: value for key, value in rows if value}\n",
    # := inside a comprehension binds in the function, after the comprehension ran.
    "def f(rows):\n    seen = [last := row for row in rows]\n    return last, seen\n",
    # A generator expression runs past its first iterable only when consumed.
    "def f(rows):\n    pending = (row * factor for row in rows)\n    factor = 2\n    return list(pending)\n",
    # with, except and match targets bind.
    "def f(path):\n    with open(path) as handle:\n        return handle.read()\n",
    "def f():\n    try:\n        pass\n    except ValueError as error:\n        return error\n",
    "def f(value):\n    match value:\n        case {'kind': kind, **rest}:\n            return kind, rest\n        case [first, *others]:\n            return first, others\n        case other:\n            return other\n",
    # A local annotation is never evaluated.
    "def f():\n    value: Later = 1\n    return value\n",
    # An argument is bound when the function starts.
    "x = 1\ndef f(x):\n    print(x)\n    x = 2\n",
    "def f(*args, key=None, **kwargs):\n    return args, key, kwargs\n",
])
def test_what_python_does_not_make_an_unbound_local_read_is_not_reported(source):
    found = local_names(source)
    assert found == []


# --- Module globals nothing binds --------------------------------------------------


def test_an_unbound_global_is_reported(tmp_path):
    files = {"app/worker.py": '''
    from datetime import datetime

    def delete(item):
        return item, datetime.now(timezone.utc)
    '''}
    found = global_names(tmp_path, "app/worker.py", files)
    assert found == [(5, "timezone")]


@pytest.mark.parametrize("source", [
    # Builtins and implicit module names.
    "print(len(__file__), __name__)\n",
    # Bound by the module, an import, a def, a class, or assigned under global.
    "import os.path\nfrom json import loads as parse\nos.getcwd(); parse('1')\n",
    "def f():\n    return C()\nclass C:\n    pass\n",
    "def setup():\n    global CACHE\n    CACHE = {}\ndef read():\n    return CACHE\n",
    # with, except, for, match and := at module level bind.
    "with open(__file__) as handle:\n    pass\nprint(handle)\n",
    "try:\n    pass\nexcept ValueError as error:\n    pass\nfor item in []:\n    pass\nprint(item)\n",
    "match 1:\n    case value:\n        pass\nprint(value)\n",
    "if (found := 1):\n    print(found)\n",
    # A comprehension's variables and a function's locals are not module globals.
    "print([row for row in range(3)])\ndef f(a):\n    b = a\n    return b\n",
    # A class body reads its own names.
    "class C:\n    size = 1\n    double = size * 2\n",
])
def test_names_something_binds_are_not_reported(tmp_path, source):
    found = global_names(tmp_path, "app/module.py", {"app/module.py": source})
    assert found == []


def test_a_class_body_name_is_not_visible_to_its_methods(tmp_path):
    files = {"app/module.py": '''
    class C:
        limit = 3

        def f(self):
            return limit
    '''}
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(6, "limit")]


def test_a_global_declaration_without_an_assignment_does_not_bind(tmp_path):
    files = {"app/module.py": "def f():\n    global missing\n    return missing\n"}
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(3, "missing")]


def test_a_star_import_without_all_supplies_its_public_names(tmp_path):
    files = {
        "app/config.py": "import os\nSETTING = 1\n_private = 2\n",
        "app/module.py": "from config import *\nprint(SETTING, os.getcwd(), _private)\n",
    }
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(2, "_private")]


def test_a_star_import_with_all_supplies_only_those_names(tmp_path):
    files = {
        "app/config.py": "__all__ = ['SETTING']\nSETTING = 1\nOTHER = 2\n",
        "app/module.py": "from config import *\nprint(SETTING, OTHER)\n",
    }
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(2, "OTHER")]


def test_all_extended_at_module_level_is_followed(tmp_path):
    files = {
        "app/config.py": "__all__ = ['A']\n__all__ += ['B']\n__all__.extend(['C'])\nA = B = C = 1\n",
        "app/module.py": "from config import *\nprint(A, B, C)\n",
    }
    found = global_names(tmp_path, "app/module.py", files)
    assert found == []


def test_a_two_module_chain_of_star_imports_is_followed(tmp_path):
    files = {
        "app/base.py": "BASE = 1\n",
        "app/config.py": "from base import *\nCONFIG = 2\n",
        "app/module.py": "from config import *\nprint(BASE, CONFIG, MISSING)\n",
    }
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(2, "MISSING")]


def test_relative_and_app_folder_star_imports_resolve(tmp_path):
    files = {
        "app/package/__init__.py": "",
        "app/package/shared.py": "SHARED = 1\n",
        "app/package/user.py": "from .shared import *\nprint(SHARED)\n",
        "app/config.py": "CONFIG = 1\n",
        # A test folder that puts the app folder on sys.path, as functional_tests do.
        "tests/test_module.py": "from config import *\nprint(CONFIG)\n",
    }
    found = global_names(tmp_path, "app/package/user.py", files)
    assert found == []
    found = global_names(tmp_path, "tests/test_module.py", files)
    assert found == []


def test_a_star_import_outside_the_repository_is_reported_not_guessed(tmp_path):
    files = {"app/module.py": "from os.path import *\nprint(join('a', 'b'), anything)\n"}
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(1, "*")]


def test_a_star_import_reaching_an_unresolvable_module_is_reported(tmp_path):
    files = {
        "app/config.py": "from os.path import *\n",
        "app/module.py": "from config import *\nprint(join('a'))\n",
    }
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(1, "*")]


def test_an_unreadable_all_is_reported(tmp_path):
    files = {
        "app/config.py": "__all__ = [name for name in ('A',)]\nA = 1\n",
        "app/module.py": "from config import *\nprint(A)\n",
    }
    found = global_names(tmp_path, "app/module.py", files)
    assert found == [(1, "*")]


# --- The script and the repository -------------------------------------------------


def run_script(*arguments):
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_names_before_assignment.py"), *arguments],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )


def test_the_script_fails_with_an_annotation(tmp_path):
    broken = tmp_path / "broken.py"
    broken.write_text("x = 1\ndef f():\n    print(x)\n    x = 2\n    return missing\n", encoding="utf-8")
    result = run_script(str(broken))
    assert result.returncode == 1
    assert ",line=3,col=11::'x' is read before this function binds it" in result.stdout
    assert ",line=5,col=12::'missing' is read as a module global" in result.stdout


def test_the_repository_reports_nothing():
    """Every scanned folder, as CI runs it: no name read where nothing binds it."""
    result = run_script()
    assert result.returncode == 0, result.stdout


def test_the_syntax_check_workflow_runs_the_check_on_every_scanned_folder():
    workflow = (REPO_ROOT / ".github" / "workflows" / "python-syntax-check.yml").read_text(encoding="utf-8")
    assert "python scripts/check_names_before_assignment.py" in workflow
    for folder in check.DEFAULT_PATHS:
        assert f"'{folder}/**.py'" in workflow, folder


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
