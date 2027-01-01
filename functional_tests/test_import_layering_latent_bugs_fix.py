# test_import_layering_latent_bugs_fix.py
#!/usr/bin/env python3
"""
Functional test for the four latent import bugs found while mapping the import graph.
Version: 1.0.215
Implemented in: 1.0.215

This test ensures that:

- functions_chat_agent_selection imports require_active_group, so a group agent requested
  without a group id resolves against the user's active group, and only the
  failures require_active_group documents (no active group, group gone, not a
  member) leave the group out;
- the admin Semantic Kernel plugins endpoint in app.py reads the global-mode
  kernel from builtins, where the loader stores it, instead of a module global
  app.py never binds;
- functions_settings no longer defines encrypt_key/decrypt_key, which referred to
  an undefined `app`, could not build a Fernet key and had no callers;
- functional_tests/force_refresh_public_workspace_metrics.py compiles (it used
  `import *` inside a function).

Functions are compiled from source with their free names supplied, so no Flask
app, Cosmos or Key Vault is needed.
"""

import ast
import builtins
import os
import sys
from types import SimpleNamespace

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO_ROOT, 'application', 'single_app')
CHATS = os.path.join(APP_DIR, 'functions_chat_agent_selection.py')
APP = os.path.join(APP_DIR, 'app.py')
SETTINGS = os.path.join(APP_DIR, 'functions_settings.py')
METRICS_SCRIPT = os.path.join(REPO_ROOT, 'functional_tests', 'force_refresh_public_workspace_metrics.py')


def _tree(path):
    with open(path, 'r', encoding='utf-8-sig') as handle:
        return ast.parse(handle.read(), filename=path)


def _load_function(path, name, namespace):
    tree = _tree(path)
    node = next(item for item in ast.walk(tree)
                if isinstance(item, ast.FunctionDef) and item.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, 'exec'), namespace)
    return namespace[name]


def _module_imports(path, module):
    names = set()
    for node in _tree(path).body:
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names |= {alias.asname or alias.name for alias in node.names}
    return names


def _agent_builder(require_active_group):
    group_agent = {'id': 'agent-g', 'name': 'Group agent'}
    namespace = {
        'get_personal_agents': lambda user_id: [],
        'get_global_agents': lambda: [],
        'are_global_agents_available': lambda settings: False,
        'require_active_group': require_active_group,
        'find_group_by_id': lambda group_id: {'id': group_id, 'name': 'Team'},
        'get_user_role_in_group': lambda group_doc, user_id: 'User',
        'get_group_agents': lambda group_id: [group_agent],
    }
    return _load_function(CHATS, '_build_user_accessible_chat_agents', namespace)


def test_chat_agent_resolution_uses_the_active_group():
    """A group agent requested without a group id resolves against the active group."""
    print('🔍 Checking that functions_chat_agent_selection imports and uses require_active_group...')
    assert 'require_active_group' in _module_imports(CHATS, 'functions_group'), (
        'functions_chat_agent_selection must import require_active_group from functions_group at module level')
    settings = {'per_user_semantic_kernel': True, 'merge_global_semantic_kernel_with_workspace': False}
    requested = {'id': 'agent-g', 'is_group': True}

    build = _agent_builder(lambda user_id: 'group-1')
    candidates = build('user-1', settings, requested)
    assert [(c['id'], c['group_id'], c['group_name']) for c in candidates] == [('agent-g', 'group-1', 'Team')], candidates

    for error in (ValueError('No active group selected'), LookupError('Group not found'),
                  PermissionError('User is not a member of this group')):
        def failing(user_id, error=error):
            raise error
        assert _agent_builder(failing)('user-1', settings, requested) == []

    def broken(user_id):
        raise RuntimeError('settings store unavailable')
    try:
        _agent_builder(broken)('user-1', settings, requested)
    except RuntimeError:
        pass
    else:
        raise AssertionError('an unexpected failure must not be swallowed')
    print('✅ The active group is used; only its documented failures leave the group out')


def test_plugins_endpoint_reads_the_kernel_from_builtins():
    """The admin plugins endpoint reads builtins.kernel and reports when it is not set."""
    print('🔍 Checking the Semantic Kernel plugins endpoint in app.py...')
    function = next(node for node in ast.walk(_tree(APP))
                    if isinstance(node, ast.FunctionDef) and node.name == 'list_semantic_kernel_plugins')
    assert not any(isinstance(node, ast.Global) for node in ast.walk(function)), 'no `global kernel`'
    endpoint = _load_function(APP, 'list_semantic_kernel_plugins', {'builtins': builtins})
    had_kernel = hasattr(builtins, 'kernel')
    saved = getattr(builtins, 'kernel', None)
    try:
        if had_kernel:
            del builtins.kernel
        assert endpoint() == ({'error': 'Kernel not initialized'}, 500)
        plugin = SimpleNamespace(functions={'f': SimpleNamespace(name='lookup')})
        builtins.kernel = SimpleNamespace(plugins={'maps': plugin})
        assert endpoint() == {'plugins': {'maps': ['lookup']}}
    finally:
        if had_kernel:
            builtins.kernel = saved
        elif hasattr(builtins, 'kernel'):
            del builtins.kernel
    print('✅ The endpoint lists the global kernel\'s plugins, or says it is not initialized')


def test_unused_broken_key_helpers_are_gone():
    """functions_settings defines no encrypt_key/decrypt_key and no longer imports Fernet for them."""
    print('🔍 Checking that the unused key helpers were removed from functions_settings...')
    tree = _tree(SETTINGS)
    defined = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert not {'encrypt_key', 'decrypt_key'} & defined, defined & {'encrypt_key', 'decrypt_key'}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not {'Fernet', 'InvalidToken'} & names
    print('✅ encrypt_key and decrypt_key are gone')


def test_metrics_refresh_script_compiles():
    """force_refresh_public_workspace_metrics.py compiles: no import * inside a function."""
    print('🔍 Compiling force_refresh_public_workspace_metrics.py...')
    with open(METRICS_SCRIPT, 'r', encoding='utf-8-sig') as handle:
        compile(handle.read(), METRICS_SCRIPT, 'exec')
    print('✅ The script compiles')


if __name__ == '__main__':
    failed = False
    for test in (
        test_chat_agent_resolution_uses_the_active_group,
        test_plugins_endpoint_reads_the_kernel_from_builtins,
        test_unused_broken_key_helpers_are_gone,
        test_metrics_refresh_script_compiles,
    ):
        try:
            test()
        except Exception as error:
            failed = True
            print(f'❌ {test.__name__} failed: {error}')
    sys.exit(1 if failed else 0)
