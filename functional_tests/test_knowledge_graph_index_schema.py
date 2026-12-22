#!/usr/bin/env python3
# test_knowledge_graph_index_schema.py
"""
Functional test for the knowledge graph AI Search index and container declarations.
Version: 1.0.350
Implemented in: 1.0.350

This test ensures that the graph index schema has the contract's fields, that its deployer
copies are identical, that the index takes part in the embedding model checks, that the deployer
that creates the search indexes creates this one too, and that the Azure CLI deployer declares the three graph containers.
"""

import json
import re
import sys
from pathlib import Path

import pytest
from azure.search.documents.indexes.models import SearchIndex

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

SCHEMA = APP / "static" / "json" / "ai_search-index-graph.json"
COPIES = (
    ROOT / "artifacts" / "ai_search_index",
    ROOT / "deployers" / "terraform" / "artifacts",
    ROOT / "deployers" / "azurecli",
)


def _schema():
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


def test_schema_has_the_contract_fields():
    index = SearchIndex.deserialize(_schema())
    fields = {field.name: field for field in index.fields}
    assert index.name == "simplechat-graph-index"
    assert set(fields) == {
        "id", "node_id", "scope_key", "graph_version", "name", "entity_type", "description",
        "embedding", "embedding_profile_id",
    }
    assert [name for name, field in fields.items() if field.key] == ["id"]
    assert all(fields[name].filterable for name in ("scope_key", "graph_version", "embedding_profile_id"))
    assert fields["graph_version"].type == "Edm.Int32"
    assert fields["name"].searchable and fields["description"].searchable
    profiles = {profile.name for profile in index.vector_search.profiles}
    assert fields["embedding"].vector_search_profile_name in profiles


@pytest.mark.parametrize("directory", COPIES, ids=lambda path: path.name)
def test_deployer_copies_match(directory):
    assert json.loads((directory / SCHEMA.name).read_text(encoding="utf-8")) == _schema()


def test_embedding_model_checks_include_the_graph_index():
    from functions_embedding_profile import EMBEDDING_SEARCH_INDEXES

    assert "simplechat-graph-index" in EMBEDDING_SEARCH_INDEXES


def test_deployment_creates_the_index_with_the_others():
    source = (ROOT / "deployers" / "bicep" / "deployment_configuration.py").read_text(encoding="utf-8")
    assert 'for kind in ("user", "group", "public", "graph"):' in source


def test_azure_cli_deployer_declares_the_graph_containers():
    source = (ROOT / "deployers" / "azurecli" / "deploy-simplechat.ps1").read_text(encoding="utf-8")
    declared = dict(re.findall(r'@\{ Name = "(\w+)"; PartitionKeyPath = "([^"]+)"', source))
    assert declared["graph_extractions"] == "/source_id"
    assert declared["graph_elements"] == "/graph_key"
    assert declared["graph_versions"] == "/scope_key"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
