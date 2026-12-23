#!/usr/bin/env python3
# test_v2_knowledge_graph_section.py
"""
Functional test for the V2 knowledge graph section, its client and its graph library.
Version: 1.0.357
Implemented in: 1.0.357

This test ensures that:
- the typed client, validators, view model, fixtures and badge behave (the TypeScript checks);
- the server reports the Knowledge graph section for personal, group and public workspaces only where
  administrators allow the graph, to every role that can view the workspace, public readers included;
- the graph library is pinned, has its licence notice, and stays out of the main bundle;
- the development-only switch and its made-up data never reach a production build.
"""

import ast
import json
import re
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.agent_delegation import APP_ROOT, execute_functions  # noqa: E402
from test_support.knowledge_graph_fixture import build_graph, run_typescript  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_v2_group_workspace_context import environment, read_as  # noqa: E402,F401 - the real builder's harness

V2_DIR = ROOT / "application" / "v2_ui"
SRC = V2_DIR / "src"
BUILD = ROOT / "application" / "single_app" / "static" / "v2"
CANVAS = SRC / "components" / "knowledgeGraph" / "GraphCanvas.tsx"
# String literals a minifier keeps, that exist only in the switch and in the generator.
DEV_ONLY_MARKERS = ("simplechat-dev-knowledge-graph", "Review access every quarter")


def _read(path):
    return path.read_text(encoding="utf-8")


def test_knowledge_graph_logic():
    """Run the client, validator, view, fixture and badge checks."""
    assert_app_version_at_least("1.0.357")
    result = run_typescript(ROOT / "functional_tests" / "test_v2_knowledge_graph_logic.ts")
    assert result.returncode == 0, f"Knowledge graph checks failed:\n{result.stdout}\n{result.stderr}"
    assert result.stdout.count("  ok  ") >= 21, result.stdout


def _personal_sections(settings):
    """Run the real personal section builder and resolver with the other services stubbed."""
    resolver = {
        "KNOWLEDGE_GRAPH_SCOPE_PERSONAL": "personal", "KNOWLEDGE_GRAPH_SCOPE_GROUP": "group",
        "KNOWLEDGE_GRAPH_SCOPE_TYPES": ("personal", "group", "public"),
        "functions_settings": SimpleNamespace(normalize_knowledge_graph_allowed_user_ids=lambda ids: ids or []),
    }
    execute_functions("functions_knowledge_graph_settings.py", {
        "_scope_id", "is_knowledge_graph_allowed_for_scope",
    }, resolver)
    source = ast.parse(_read(APP_ROOT / "functions_workspace_sections.py"))
    constants = {
        target.id: ast.literal_eval(node.value)
        for node in source.body if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id.isupper()
    }
    namespace = {
        **constants, "logging": SimpleNamespace(WARNING=30), "log_event": Mock(),
        "CHAT_LINKS_DISABLED_REASON": "Links are off.", "chat_links_enabled": lambda _settings: True,
        "is_governance_access_allowed": Mock(return_value=True),
        "is_action_scope_access_allowed": Mock(return_value=True),
        "is_user_workflows_enabled_for_user": Mock(return_value=False),
        "is_file_sync_enabled_for_user": Mock(return_value=False),
        "is_knowledge_graph_allowed_for_scope": resolver["is_knowledge_graph_allowed_for_scope"],
        "_DENIED_BY_GOVERNANCE": "Restricted.",
    }
    execute_functions("functions_workspace_sections.py", {
        "_section", "_governance_allows", "knowledge_graph_section_reported", "build_workspace_section_availability",
    }, namespace)
    return namespace["build_workspace_section_availability"](settings, "user-1")["sections"]


@pytest.mark.parametrize("settings", [
    {}, {"enable_knowledge_graph": None},
    {"enable_knowledge_graph": False, "enable_knowledge_graph_personal": True},
    {"enable_knowledge_graph": True},
    {"enable_knowledge_graph": True, "enable_knowledge_graph_personal": True},
    {"enable_knowledge_graph": True, "enable_knowledge_graph_personal": True,
     "knowledge_graph_allowed_user_ids": ["user-2"]},
])
def test_personal_section_is_not_reported_until_administrators_allow_it(settings):
    sections = _personal_sections({"enable_user_workspace": True, **settings})
    assert "graph" not in sections
    assert "documents" in sections


def test_personal_section_is_reported_when_administrators_allow_it():
    sections = _personal_sections({
        "enable_user_workspace": True, "enable_knowledge_graph": True, "enable_knowledge_graph_personal": True,
        "knowledge_graph_allowed_user_ids": ["user-1"],
    })
    assert sections["graph"] == {"enabled": True, "reason": None, "group": "knowledge"}


def test_group_section_follows_the_allowlist_and_opens_to_every_member(environment):  # noqa: F811
    assert "graph" not in read_as(environment).get_json()["sections"]
    environment.settings["enable_knowledge_graph"] = True
    assert "graph" not in read_as(environment).get_json()["sections"], "group-a is not assigned"
    environment.settings["knowledge_graph_allowed_group_ids"] = ["group-a"]
    for user_id, can_manage in (("owner", True), ("admin", True), ("manager", False), ("reader", False)):
        section = read_as(environment, user_id).get_json()["sections"]["graph"]
        assert section == {"enabled": True, "can_manage": can_manage, "reason": None, "group": "knowledge"}


def test_group_section_closes_with_the_group(environment):  # noqa: F811
    environment.settings.update({"enable_knowledge_graph": True, "knowledge_graph_require_workspace_assignment": False})
    environment.records["group-a"]["status"] = "inactive"
    sections = read_as(environment, "reader").get_json()["sections"]
    assert sections["graph"]["enabled"] is False
    assert sections["graph"]["reason"] == sections["documents"]["reason"]


def test_public_section_opens_to_a_signed_in_reader_who_is_not_a_member(environment, monkeypatch):  # noqa: F811
    helper = environment.helper
    workspace = {"id": "pub-a", "name": "Library", "status": "active", "owner": {"userId": "owner"}}
    monkeypatch.setattr(helper, "find_public_workspace_by_id", lambda _identifier: deepcopy(workspace))
    monkeypatch.setattr(helper, "get_user_role_in_public_workspace", lambda _workspace, _user: "User")
    environment.settings["enable_public_workspaces"] = True

    def sections():
        return helper.build_public_workspace_context("stranger", "pub-a", environment.settings)["sections"]

    assert "graph" not in sections()
    environment.settings["enable_knowledge_graph"] = True
    assert "graph" not in sections(), "pub-a is not assigned"
    environment.settings["knowledge_graph_allowed_public_workspace_ids"] = ["pub-a"]
    assert sections()["graph"] == {"enabled": True, "can_manage": False, "reason": None, "group": "knowledge"}


def test_every_page_hides_an_unreported_section():
    assert re.search(r"id: 'graph',.*?hideWhenUnreported: true", _read(SRC / "pages" / "workspace" / "sections.tsx"), re.S)
    assert "hideWhenUnreported: true" in _read(SRC / "pages" / "workspace" / "knowledgeGraphSections.ts")


def test_graph_library_is_pinned_and_its_notice_is_kept():
    package = json.loads(_read(V2_DIR / "package.json"))
    lock = json.loads(_read(V2_DIR / "package-lock.json"))
    pinned = package["dependencies"]["cytoscape"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", pinned), "The graph library must be pinned exactly."
    assert lock["packages"]["node_modules/cytoscape"]["version"] == pinned
    notice = _read(V2_DIR / "public" / "licenses" / "knowledge-graph-notices.txt")
    assert f"cytoscape {pinned}" in notice
    assert "The Cytoscape Consortium" in notice and "Permission is hereby granted" in notice


def _importers(module):
    pattern = re.compile(r"""(?:from|import)\s*\(?\s*['"][^'"]*""" + re.escape(module) + r"""['"]""")
    return {
        path.relative_to(SRC).as_posix(): pattern.search(_read(path)).group(0)
        for path in SRC.rglob("*.ts*") if pattern.search(_read(path))
    }


def test_graph_library_loads_only_with_the_graph_view():
    assert set(_importers("cytoscape")) == {"components/knowledgeGraph/GraphCanvas.tsx"}
    tab = _read(SRC / "components" / "knowledgeGraph" / "GraphViewTab.tsx")
    assert "lazy(() => import('./GraphCanvas'))" in tab
    # A type-only import is erased; any other static import would put the library in the main bundle.
    static = [line for path in SRC.rglob("*.ts*") for line in _read(path).splitlines()
              if re.match(r"import (?!type\b).*GraphCanvas'", line)]
    assert static == []


def test_made_up_data_is_reached_only_through_the_development_switch():
    importers = _importers("knowledgeGraphFixtures")
    assert set(importers) == {"lib/knowledgeGraphSource.ts"}
    assert importers["lib/knowledgeGraphSource.ts"].startswith("import(")
    source = _read(SRC / "lib" / "knowledgeGraphSource.ts")
    for name in ("resolveKnowledgeGraphClient", "withDevKnowledgeGraphSection", "devFixtureNodes"):
        body = source.split(f"function {name}", 1)[1].split("\n}\n", 1)[0]
        assert "import.meta.env.DEV" in body, name


def test_production_build_splits_the_library_and_drops_the_development_switch():
    if not (BUILD / "index.html").is_file():
        pytest.skip("No V2 build; run npm run build in application/v2_ui.")
    chunks = {path.name: _read(path) for path in (BUILD / "assets").glob("*.js")}
    if not any("knowledge-graph-section" in text for text in chunks.values()):
        pytest.skip("The V2 build predates the knowledge graph section.")
    for name, text in chunks.items():
        for marker in DEV_ONLY_MARKERS:
            assert marker not in text, f"{marker!r} reached the production chunk {name}"
    library = [name for name, text in chunks.items() if "min-zoomed-font-size" in text and "cose" in text]
    assert library and all(name.startswith("GraphCanvas-") for name in library), library
    entry = re.search(r'src="[^"]*/(main-[^"]+\.js)"', _read(BUILD / "index.html")).group(1)
    assert entry not in library


def test_generator_scales_and_matches_the_contract_fields():
    graph = build_graph(3000)
    assert len(graph["nodes"]) == 3000
    contract = {
        "id", "graph_key", "scope_key", "version", "item_type", "node_kind", "entity_type", "name", "name_normalized",
        "description", "aliases", "degree", "cluster_ids", "source_document_ids", "source_refs", "attributes",
    }
    assert set(graph["nodes"][0]) == contract
    assert set(graph["edges"][0]) == {
        "id", "graph_key", "scope_key", "version", "item_type", "source_node_id", "target_node_id",
        "relationship_type", "description", "weight", "source_document_ids", "source_refs", "attributes",
    }
    assert set(graph["status"]) == {
        "enabled", "published_version", "building_version", "node_count", "edge_count", "size_bytes", "updated_at", "build",
        "sources", "status", "published_at", "reading", "failure", "can_rebuild",
    }


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
