# test_orchestration_agent_selection.py
"""
Functional test for orchestration agent selection.
Version: 1.0.413
Implemented in: 0.261.087

An agent's configuration is not all equally safe to show a planner. Its naming fields are
what a planner needs to choose sensibly; its ``instructions`` are a full system prompt, and
putting one in front of the planner would both waste the context and let one agent's
instructions influence a plan it was never chosen for.

So the catalog is projected before it is shown, and the projection is checked here. Also
checked: that a user-seeded agent is treated as a hard constraint rather than a suggestion,
and that the projection is applied at the single point the planner context is built, so a
caller passing raw records cannot leak through it.
"""

import ast
import os
import sys
import types
from unittest.mock import Mock, patch

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.orchestration_attempt_modules import attempt_source
from test_support.app_stubs import APP_ROOT, stubbed_app_imports  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_support.orchestration_research import _definitions  # noqa: E402

CONTEXT = 'functions_orchestration_context.py'
ROUTE = 'route_backend_orchestration.py'

# Everything an agent record can hold that the planner must never be shown. These are not
# arbitrary: instructions is the system prompt, and the rest name internal wiring.
WITHHELD = (
    'instructions',
    'actions_to_load',
    'assigned_knowledge',
    'model_endpoint_id',
    'scope_id',
    'azure_openai_gpt_key',
)

FULL_AGENT = {
    'name': 'research_helper',
    'display_name': 'Research Helper',
    'description': 'Looks things up in the research corpus.',
    'tags': ['research'],
    'action_labels': ['search_corpus'],
    'instructions': 'You are a research assistant. SECRET SYSTEM PROMPT.',
    'actions_to_load': ['corpus_plugin'],
    'assigned_knowledge': {'workspace': 'w1'},
    'model_endpoint_id': 'endpoint-123',
    'scope_id': 'group-9',
    'azure_openai_gpt_key': 'sk-do-not-leak',
}


def _tree(module):
    with open(os.path.join(APP_ROOT, module), encoding='utf-8') as handle:
        return ast.parse(handle.read())


def _catalog_stub(builder):
    module = types.ModuleType('functions_agent_catalog')
    module.build_accessible_agent_catalog = builder
    module.build_agent_catalog_key = _definitions(
        'functions_agent_catalog.py', names={'build_agent_catalog_key'},
    )['build_agent_catalog_key']
    return module


def _agent_settings():
    from functions_orchestration_registry import get_capability

    descriptor = get_capability('agent_invoke')
    return {key: True for key in (*descriptor['settings_gates'], *descriptor['settings_gates_any'])}


def test_projection_withholds_agent_internals():
    """The planner sees an agent's naming fields and nothing else."""
    print("Testing the agent planner projection...")
    try:
        assert_app_version_at_least('0.261.087')

        with stubbed_app_imports():
            from functions_orchestration_registry import (
                AGENT_PLANNER_FIELDS,
                build_agent_planner_projection,
            )

            projected = build_agent_planner_projection([FULL_AGENT])
            assert len(projected) == 1, f"expected one agent, got {projected}"
            entry = projected[0]

            for field in WITHHELD:
                assert field not in entry, (
                    f"{field} reached the planner projection. The planner chooses an agent "
                    f"by name and purpose; it has no use for internals and every reason "
                    f"not to see them."
                )

            # And the whole record must be inside the allow-list, so a field added to an
            # agent record later cannot appear here by default.
            unexpected = set(entry) - set(AGENT_PLANNER_FIELDS)
            assert not unexpected, (
                f"projection emitted fields outside AGENT_PLANNER_FIELDS: {sorted(unexpected)}"
            )

            assert entry['name'] == 'research_helper'
            assert entry['description'], 'the planner needs a description to choose sensibly'

        print("  ok  only naming fields reach the planner")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_nameless_agents_are_dropped():
    """An agent with no name cannot be referenced by a plan, so it is not offered."""
    print("Testing that nameless agents are dropped...")
    try:
        with stubbed_app_imports():
            from functions_orchestration_registry import build_agent_planner_projection

            projected = build_agent_planner_projection([
                {'display_name': 'No Name', 'description': 'x'},
                {'name': '   '},
                {'name': 'usable', 'description': 'y'},
                'not a dict',
                None,
            ])

            names = [a['name'] for a in projected]
            assert names == ['usable'], (
                f"only referenceable agents should be offered, got {names}. A plan names an "
                f"agent by its name; offering one without a name invites a plan that cannot "
                f"be validated."
            )

        print("  ok  unreferenceable agents are not offered")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_projection_is_applied_where_the_context_is_built():
    """Raw records passed to build_planner_context are projected, not trusted."""
    print("Testing that the context builder projects rather than trusts...")
    try:
        with stubbed_app_imports():
            from functions_orchestration_context import build_planner_context

            context = build_planner_context('a question', agents=[FULL_AGENT])
            agents = context.get('agents') or []
            assert agents, 'the catalog did not reach the planner context'

            blob = repr(agents)
            for field in WITHHELD:
                assert field not in blob, (
                    f"{field} survived into the planner context. Projecting at the one "
                    f"place the context is built is what makes this safe regardless of what "
                    f"a caller passes."
                )
            assert 'SECRET SYSTEM PROMPT' not in blob, (
                "an agent's instructions reached the planner context"
            )

        print("  ok  raw records are projected at the context boundary")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_a_seeded_agent_is_a_hard_constraint():
    """Choosing an agent by hand narrows the plan rather than suggesting to it."""
    print("Testing that a seeded agent wins...")
    try:
        with stubbed_app_imports():
            from functions_orchestration_context import resolve_agent_catalog

            source = ast.dump(_tree(CONTEXT))
            assert 'resolve_agent_catalog' in source

            # A seeded agent must narrow the catalog. The user has already made the choice
            # this catalog exists to inform, so offering alternatives invites the planner to
            # overrule them -- the same reason a seeded document turns off the candidate probe.
            actual = {
                'id': 'agent-1', 'name': 'chosen_one', 'display_name': 'Current name',
                'scope_type': 'personal', 'scope_id': 'user-1',
            }
            builder = Mock(return_value=[actual, {**actual, 'id': 'agent-2', 'name': 'another'}])
            with patch.dict(sys.modules, {'functions_agent_catalog': _catalog_stub(builder)}):
                catalog = resolve_agent_catalog(
                    'user-1', settings=_agent_settings(),
                    seeds={'agent': {'name': 'chosen_one', 'display_name': 'Untrusted client name'}},
                )
            names = [a.get('name') for a in (catalog or [])]
            assert names == ['chosen_one'], (
                f"a seeded agent must be the only one offered, got {names}. A user who "
                f"picked an agent has stated a constraint, not a preference."
            )
            assert catalog[0]['display_name'] == 'Current name'
            builder.assert_called_once()

        print("  ok  a user-selected agent is the only one offered")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_catalog_resolution_failure_is_explicit():
    """A failed lookup cannot impersonate a successful empty authorized catalog."""
    print("Testing that catalog failure is explicit...")
    try:
        with stubbed_app_imports():
            from functions_orchestration_context import CatalogResolutionError, resolve_agent_catalog

            builder = Mock(side_effect=RuntimeError('PRIVATE_STORAGE_DETAIL'))
            with patch.dict(sys.modules, {'functions_agent_catalog': _catalog_stub(builder)}):
                try:
                    resolve_agent_catalog('user-1', settings=_agent_settings())
                except CatalogResolutionError as exc:
                    assert 'PRIVATE_STORAGE_DETAIL' not in exc.message
                else:
                    raise AssertionError('A failed lookup was treated as an empty catalog.')
        print("  ok  a failed lookup is not an authorization decision")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_route_resolves_the_catalog_once_per_plan():
    """Planning, execution, and retry each reauthorize once, never per step."""
    print("Testing catalog resolution placement...")
    try:
        tree = ast.parse(attempt_source())

        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == 'resolve_agent_catalog'
        ]
        parents = {
            child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
        }
        resolutions = {}
        for call in calls:
            owner = parents[call]
            while not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = parents[owner]
            resolutions[owner.name] = resolutions.get(owner.name, 0) + 1
        # bec830218 moved execution into _run_saved_plan, which orchestration_run calls; its
        # admission is _admit_attempt from 1.0.413.
        expected = {'generate': 1, '_admit_attempt': 1, '_validate_retry_context': 1}
        if resolutions != expected:
            raise AssertionError(
                f"expected one catalog resolution at each planning, execution and retry "
                f"boundary, found {resolutions}. Each request must reauthorize current "
                f"agent access rather than reuse an earlier snapshot."
            )

        # And none of them inside a loop, which would make it per-step.
        for node in ast.walk(tree):
            if isinstance(node, (ast.For, ast.While)):
                for inner in ast.walk(node):
                    if (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Name)
                        and inner.func.id == 'resolve_agent_catalog'
                    ):
                        raise AssertionError(
                            'the agent catalog is resolved inside a loop; it is a '
                            'multi-query Cosmos operation with no cache'
                        )

        print("  ok  resolved once when planning, running, and retrying")
        return True
    except Exception as e:
        print(f"Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    tests = [
        test_projection_withholds_agent_internals,
        test_nameless_agents_are_dropped,
        test_projection_is_applied_where_the_context_is_built,
        test_a_seeded_agent_is_a_hard_constraint,
        test_catalog_resolution_failure_is_explicit,
        test_route_resolves_the_catalog_once_per_plan,
    ]
    results = []
    for test in tests:
        print(f"\nRunning {test.__name__}...")
        results.append(test())

    print(f"\nResults: {sum(results)}/{len(results)} tests passed")
    sys.exit(0 if all(results) else 1)
