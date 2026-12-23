# test_flask_markup_import_fix.py
#!/usr/bin/env python3
"""
Functional test for Flask 3 Markup import compatibility.
Version: 1.0.187
Implemented in: 0.240.016

This test ensures the application imports Markup from markupsafe instead of
flask so it can start correctly on Flask 3.x. Since 1.0.186 config.py no longer
imports Markup for other modules; each module that uses Markup imports it
itself, so the check covers every application module that names Markup
(updated in 1.0.187).
"""

import ast
import os


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_DIR = os.path.join(REPO_ROOT, 'application', 'single_app')
FIX_DOC = os.path.join(REPO_ROOT, 'docs', 'explanation', 'fixes', 'v0.241.001', 'FLASK_31_MARKUP_IMPORT_FIX.md')


def read_file_text(file_path):
    with open(file_path, 'r', encoding='utf-8') as file_handle:
        return file_handle.read()


def get_imported_names(module_ast, module_name):
    imported_names = []

    for node in ast.walk(module_ast):
        if isinstance(node, ast.ImportFrom) and node.module == module_name:
            imported_names.extend(alias.name for alias in node.names)

    return imported_names


def uses_name(module_ast, name):
    """True when the module reads the bare name anywhere."""
    return any(
        isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load)
        for node in ast.walk(module_ast)
    )


def iter_application_modules():
    for root, dirs, files in os.walk(APP_DIR):
        dirs[:] = [d for d in dirs if d not in ('__pycache__', 'node_modules', 'static', 'templates')]
        for file_name in sorted(files):
            if file_name.endswith('.py'):
                file_path = os.path.join(root, file_name)
                yield file_path, ast.parse(read_file_text(file_path), filename=file_path)


def test_config_uses_markupsafe_markup_for_flask_3():
    """Ensure every module that uses Markup imports it from markupsafe, never from flask."""
    print('🔍 Validating Flask 3 Markup import compatibility...')

    flask_markup_modules = []
    unimported_users = []
    markupsafe_users = []

    for file_path, module_ast in iter_application_modules():
        relative_path = os.path.relpath(file_path, REPO_ROOT)
        if 'Markup' in get_imported_names(module_ast, 'flask'):
            flask_markup_modules.append(relative_path)
        if uses_name(module_ast, 'Markup'):
            if 'Markup' in get_imported_names(module_ast, 'markupsafe'):
                markupsafe_users.append(relative_path)
            else:
                unimported_users.append(relative_path)

    assert not flask_markup_modules, (
        f'Markup must not be imported from flask on Flask 3.x: {flask_markup_modules}'
    )
    assert not unimported_users, (
        'These modules use Markup without importing it from markupsafe themselves '
        f'(config.py no longer provides it): {unimported_users}'
    )
    assert markupsafe_users, (
        'Expected at least one application module (app.py renders Markup) to import Markup from markupsafe.'
    )
    assert os.path.join('application', 'single_app', 'app.py') in markupsafe_users, (
        'app.py should import Markup from markupsafe for Flask 3.x compatibility.'
    )

    print(f'✅ Markup comes from markupsafe in {len(markupsafe_users)} module(s): {markupsafe_users}')


def test_flask_markup_fix_documentation_exists():
    """Ensure the fix documentation records the Flask 3 compatibility change."""
    print('🔍 Validating Flask 3 Markup fix documentation...')

    fix_doc_content = read_file_text(FIX_DOC)

    assert 'Fixed/Implemented in version: **0.240.016**' in fix_doc_content, (
        'Fix documentation should reference the current implementation version.'
    )
    assert 'ImportError' in fix_doc_content, (
        'Fix documentation should describe the startup import failure.'
    )
    assert 'markupsafe' in fix_doc_content.lower(), (
        'Fix documentation should mention the markupsafe import path.'
    )
    assert 'Flask 3' in fix_doc_content, (
        'Fix documentation should explicitly call out the Flask 3 compatibility issue.'
    )

    print('✅ Flask 3 Markup fix documentation is present')


if __name__ == '__main__':
    test_config_uses_markupsafe_markup_for_flask_3()
    print()
    test_flask_markup_fix_documentation_exists()
