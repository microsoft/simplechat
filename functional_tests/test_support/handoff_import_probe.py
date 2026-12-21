# handoff_import_probe.py
"""
Cold-import probe for the chat workflow hand-off modules, shared by
test_orchestration_workflow_handoff_imports.py (normal interpreter) and
test_orchestration_workflow_handoff_imports_optimized.py (``python -O``).

Each probe is a fresh interpreter that loads the application in one import order, so the thirty
orders take minutes; the two files split them so neither holds all thirty against the suite's
per-file limit.
"""

from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "application" / "single_app"
TESTS = ROOT / "functional_tests"
HANDOFFS_MODULE = "functions_orchestration_workflow_handoffs"
BUILDER_MODULE = "functions_workflow_handoff_builder"
DECISIONS_MODULE = "functions_orchestration_workflow_handoff_decisions"
PROPOSALS_MODULE = "functions_orchestration_workflow_proposals"
PROBE = r'''
import ast
import importlib
from pathlib import Path
import sys

sys.path[:0] = sys.argv[1:3]
from test_support.offline_bootstrap import offline_app_imports

HANDOFF_MODULES = (
    "functions_orchestration_workflow_handoffs",
    "functions_workflow_handoff_builder",
    "functions_orchestration_workflow_handoff_decisions",
)


def lazy_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        (node.module, alias.name)
        for function in ast.walk(tree) if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for node in ast.walk(function) if isinstance(node, ast.ImportFrom) and node.module
        for alias in node.names
    }


with offline_app_imports() as environment:
    for name in sys.argv[3:]:
        importlib.import_module(name)
    handoffs = importlib.import_module(HANDOFF_MODULES[0])
    builder = importlib.import_module(HANDOFF_MODULES[1])
    # A step, a plan check, a recovery, a decision and the reply run after the application loaded
    # its settings, and the draft service and the decisions load only after them, as they do in the
    # application.
    importlib.import_module("functions_settings")
    drafts = importlib.import_module("functions_workflow_drafts")
    schema = importlib.import_module("functions_orchestration_schema")
    registry = importlib.import_module("functions_orchestration_registry")
    decisions = importlib.import_module(HANDOFF_MODULES[2])
    proposals = importlib.import_module("functions_orchestration_workflow_proposals")
    workflow_runs = importlib.import_module("functions_orchestration_workflow_runs")
    routes = importlib.import_module("route_backend_orchestration")
    if drafts.build_handoff_definition is not builder.build_handoff_definition:
        raise AssertionError("The draft service resolved a different builder")
    if handoffs.WORKFLOW_HANDOFF_INVALID_CODE != schema.WORKFLOW_HANDOFF_INVALID_CODE:
        raise AssertionError("The step and the schema resolved different hand-off codes")
    if handoffs.CAPABILITY_WORKFLOW_HANDOFF != registry.CAPABILITY_WORKFLOW_HANDOFF:
        raise AssertionError("The step and the registry resolved different capability ids")
    if decisions.workflow_handoff_id is not handoffs.workflow_handoff_id:
        raise AssertionError("The decisions resolved a different hand-off id")
    if decisions.chat_delivery_seed_for is not workflow_runs.chat_delivery_seed_for:
        raise AssertionError("The decisions resolved a different chat delivery seed")
    if decisions.URL_ACCESS_NOTE != proposals.URL_ACCESS_NOTE:
        raise AssertionError("The decisions resolved a different URL access note")
    if routes._workflow_handoffs() is not decisions:
        raise AssertionError("The routes resolved a different decisions module")
    app_dir = Path(sys.argv[1])
    edges = set()
    for path in sorted(app_dir.glob("functions_*.py")):
        edges |= {
            edge for edge in lazy_imports(path)
            if path.stem in HANDOFF_MODULES or edge[0] in HANDOFF_MODULES
        }
    if not any(module in HANDOFF_MODULES for module, _ in edges):
        raise AssertionError("The lazy imports into the hand-off modules were not found")
    if not any(module not in HANDOFF_MODULES for module, _ in edges):
        raise AssertionError("The lazy imports out of the hand-off modules were not found")
    for module, attribute in sorted(edges):
        if not hasattr(importlib.import_module(module), attribute):
            raise AssertionError(f"A lazy import of {module}.{attribute} does not resolve")
    if "app" in sys.argv[3:] and not hasattr(importlib.import_module("app"), "app"):
        raise AssertionError("The web bootstrap did not complete")
    if environment.network_attempts:
        raise AssertionError("A cold import swallowed a network attempt")
print("PASS: workflow hand-off modules cold imports")
'''


# The orders the application loads the hand-off modules in.
IMPORT_ORDERS = [
    ("app",),
    ("functions_settings", HANDOFFS_MODULE, "route_backend_orchestration"),
    ("functions_orchestration_scheduler",),
    ("functions_orchestration_schema", HANDOFFS_MODULE),
    (HANDOFFS_MODULE, "functions_orchestration_schema"),
    ("functions_orchestration_executor", HANDOFFS_MODULE),
    (BUILDER_MODULE, "functions_settings", "functions_workflow_drafts"),
    ("functions_settings", "functions_workflow_drafts", BUILDER_MODULE),
    ("functions_settings", DECISIONS_MODULE, "route_backend_orchestration"),
    ("functions_settings", "route_backend_orchestration", DECISIONS_MODULE),
    ("functions_settings", HANDOFFS_MODULE, DECISIONS_MODULE),
    ("functions_settings", DECISIONS_MODULE, HANDOFFS_MODULE),
    ("functions_settings", PROPOSALS_MODULE, DECISIONS_MODULE),
    ("functions_settings", DECISIONS_MODULE, PROPOSALS_MODULE),
]


def order_id(order):
    """A short pytest id for one import order."""
    return "+".join(
        name.removeprefix("functions_orchestration_").removeprefix("functions_") for name in order
    )


def run_probe(order, optimized):
    command = [sys.executable, "-B"]
    if optimized:
        command.append("-O")
    process = subprocess.run(
        command + ["-c", PROBE, str(APP), str(TESTS), *order],
        capture_output=True, text=True, timeout=300, check=False,
    )
    if process.returncode != 0 or "PASS:" not in process.stdout:
        raise AssertionError(process.stdout[-8000:] + process.stderr[-8000:])
