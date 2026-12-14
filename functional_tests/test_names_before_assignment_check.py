# test_names_before_assignment_check.py
"""Functional test for the check of names read before their function binds them.

Version: 1.0.220
Implemented in: 1.0.220

Run 24, NASA-02 turn 3: ``frames()`` in route_backend_user_input.py read the enclosing
function's ``frame`` and, further down, bound ``frame`` as a loop variable, so the read raised
UnboundLocalError and the turn ended with no reply. This test ensures that
scripts/check_names_before_assignment.py reports that shape (and the in-function import
shape agent_orchestrator_groupchat.py had), that it skips what Python does not make local,
and that the fixed files and the application report nothing.
"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_names_before_assignment as check  # noqa: E402


def names(source):
    return [(line, name, bound_at) for _path, line, _column, name, bound_at in check.findings_in_source(source)]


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
    assert names(source) == [(7, "frame", 10)]


def test_an_import_inside_the_function_after_the_read_is_reported():
    """The shape agent_orchestrator_groupchat.py had: the module imports asyncio too."""
    source = '''
import asyncio

def callback(message):
    if asyncio.iscoroutinefunction(message):
        import asyncio
        asyncio.create_task(message())
'''
    assert names(source) == [(5, "asyncio", 6)]


@pytest.mark.parametrize("source", [
    # Bound before it is read.
    "x = 1\ndef f():\n    x = 2\n    return x\n",
    # Declared global or nonlocal: not local.
    "x = 1\ndef f():\n    global x\n    print(x)\n    x = 2\n",
    "def f():\n    x = 1\n    def g():\n        nonlocal x\n        print(x)\n        x = 2\n",
    # A nested function's binding is its own, not the outer function's.
    "x = 1\ndef f():\n    print(x)\n    def g():\n        x = 2\n",
    # A comprehension variable is the comprehension's own.
    "x = 1\ndef f():\n    print(x)\n    return [x for x in range(3)]\n",
    # A class body's names are not visible to its methods.
    "class C:\n    x = 1\n    def f(self):\n        print(x)\n        x = 2\n",
    # An argument is bound when the function starts.
    "x = 1\ndef f(x):\n    print(x)\n    x = 2\n",
])
def test_what_python_does_not_make_local_is_not_reported(source):
    assert names(source) == []


def test_the_fixed_files_report_nothing():
    fixed = [
        REPO_ROOT / "application" / "single_app" / "route_backend_user_input.py",
        REPO_ROOT / "application" / "single_app" / "agent_orchestrator_groupchat.py",
    ]
    for path in fixed:
        assert check.findings_in_source(path.read_text(encoding="utf-8-sig"), str(path)) == []


def test_the_script_fails_with_an_annotation_and_passes_on_the_application(tmp_path):
    broken = tmp_path / "broken.py"
    broken.write_text("x = 1\ndef f():\n    print(x)\n    x = 2\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_names_before_assignment.py"), str(broken)],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert result.returncode == 1 and "::error file=" in result.stdout and ",line=3," in result.stdout
    clean = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "check_names_before_assignment.py"), "application/single_app"],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert clean.returncode == 0, clean.stdout


def test_the_syntax_check_workflow_runs_the_check():
    workflow = (REPO_ROOT / ".github" / "workflows" / "python-syntax-check.yml").read_text(encoding="utf-8")
    assert "python scripts/check_names_before_assignment.py" in workflow


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
