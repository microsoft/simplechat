# test_chat_scope_tag_filter_fix.py
"""
Functional test for chat scoped tag filter enforcement.
Version: 0.261.547
Implemented in: 0.240.029

This test ensures that hybrid chat search applies the selected tag filter
consistently for personal, group, and public scopes so chat answers stay
inside the selected document tag scope.
"""

import ast
import os
import sys
from test_support.versioning import assert_app_version_at_least


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUNCTIONS_SEARCH_FILE = os.path.join(
    ROOT_DIR,
    "application",
    "single_app",
    "functions_search.py",
)
CONFIG_FILE = os.path.join(
    ROOT_DIR,
    "application",
    "single_app",
    "config.py",
)


def read_file(path):
    with open(path, "r", encoding="utf-8") as file_handle:
        return file_handle.read()


SEARCH_HELPERS = {
    "BASE_SEARCH_SELECT_FIELDS",
    "SEARCH_SELECT_FIELDS_BY_SCOPE",
    "get_search_select_fields",
    "_combine_odata_filters",
    "_normalize_document_filter_mode",
    "_build_document_content_filter",
}


def load_search_helpers(content):
    """Run the pure filter and select-field helpers of functions_search.py."""
    tree = ast.parse(content)
    nodes = [
        node for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in SEARCH_HELPERS)
        or (isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in SEARCH_HELPERS for target in node.targets
        ))
    ]
    namespace = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), FUNCTIONS_SEARCH_FILE, "exec"), namespace)
    return namespace, tree


def test_hybrid_search_applies_tag_filters_to_personal_group_and_public_scopes():
    """Verify every scoped hybrid search query carries the tag filter clause.

    45a9c0c89 (#1855, semantic search fallback) replaced the per-scope filter
    strings with one ``_search_index`` helper inside ``hybrid_search``: each
    scope passes its access filter, and the helper combines it with the shared
    document/tag content filter.
    """
    print("Testing scoped hybrid search tag filters...")

    content = read_file(FUNCTIONS_SEARCH_FILE)
    helpers, tree = load_search_helpers(content)

    tags_clause = "document_tags/any(t: t eq 'finance')"
    content_filter = helpers["_build_document_content_filter"](None, tags_clause)
    for scope_name, access_filter in (
        ("personal", "user_id eq 'u1'"),
        ("group", "(group_id eq 'g1')"),
        ("public", "(public_workspace_id eq 'p1')"),
    ):
        combined = helpers["_combine_odata_filters"](access_filter, content_filter, None)
        assert combined == f"{access_filter} and {tags_clause}", combined
        assert "document_tags" in helpers["get_search_select_fields"](scope_name), scope_name

    hybrid_search = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "hybrid_search"
    )
    hybrid_source = ast.get_source_segment(content, hybrid_search)
    search_index = next(
        node for node in ast.walk(hybrid_search)
        if isinstance(node, ast.FunctionDef) and node.name == "_search_index"
    )
    search_index_source = ast.get_source_segment(content, search_index)
    assert "tags_filter_clause = build_tags_filter(tags_filter)" in hybrid_source
    assert "content_filter = _build_document_content_filter(" in hybrid_source
    assert "scope_filter_clause, content_filter, selection_filter," in search_index_source
    assert '"filter": combined_filter,' in search_index_source
    assert '"select": get_search_select_fields(scope_name),' in search_index_source

    searched_scopes = {
        call.args[2].value
        for call in ast.walk(hybrid_search)
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", None) == "_search_index"
        and len(call.args) >= 3 and isinstance(call.args[2], ast.Constant)
    }
    assert searched_scopes == {"personal", "group", "public"}, searched_scopes

    print("Scoped hybrid search tag filters passed")
    return True


def test_config_version_is_bumped_for_chat_scope_tag_filter_fix():
    """Verify config version was bumped for the scoped chat tag filter fix."""
    print("🔍 Testing config version bump...")

    config_content = read_file(CONFIG_FILE)
    assert_app_version_at_least("0.240.029")

    print("✅ Config version bump passed")
    return True


if __name__ == "__main__":
    tests = [
        test_hybrid_search_applies_tag_filters_to_personal_group_and_public_scopes,
        test_config_version_is_bumped_for_chat_scope_tag_filter_fix,
    ]

    results = []
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())

    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    sys.exit(0 if success else 1)