# test_search_index_registry.py
#!/usr/bin/env python3
"""
Functional test for the list of Azure AI Search indexes the application manages.
Version: 1.0.504
Implemented in: 1.0.504

This test ensures that an index on the list is known everywhere one has to be: the startup clients, the
checks made before the embedding model is changed, the definition files of the application and of every
deployer, and the instructions for people who deploy or change the embedding model.
"""

import ast
import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path[:0] = [str(Path(__file__).resolve().parent), str(APP)]

import functions_search_indexes as listed  # noqa: E402

INDEXES = listed.MANAGED_SEARCH_INDEXES
CONVERSATIONS = [index for index in INDEXES if index.setting]
DEFINITION_FOLDERS = (
    "application/single_app/static/json", "artifacts/ai_search_index", "deployers/azurecli", "deployers/terraform/artifacts",
)


def by_type(index):
    return index.type


def text(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_every_index_has_its_own_names():
    for field in ("type", "name", "client_key"):
        values = [getattr(index, field) for index in INDEXES]
        assert all(values) and len(set(values)) == len(values), field
    assert len(CONVERSATIONS) == 2


@pytest.mark.parametrize("value", ["", None, "other", "User", "../user", 1, ["user"], {"type": "user"}])
def test_only_a_type_on_the_list_is_an_index(value):
    assert listed.managed_search_index(value) is None


@pytest.mark.parametrize("index", INDEXES, ids=by_type)
def test_the_definition_is_the_same_everywhere(index):
    assert listed.managed_search_index(index.type) is index
    definition = json.loads(Path(index.schema_path).read_text(encoding="utf-8"))
    assert definition["name"] == index.name
    for folder in DEFINITION_FOLDERS:
        path = ROOT / folder / index.schema_file
        assert path.is_file(), f"{path} is missing"
        assert json.loads(path.read_text(encoding="utf-8"))["name"] == index.name, path


def test_no_definition_file_is_left_out_of_the_list():
    files = {path.name for path in (APP / "static" / "json").glob("ai_search-index-*.json")}
    assert files == {index.schema_file for index in INDEXES}


def test_startup_and_the_embedding_checks_read_the_list():
    profile = importlib.import_module("functions_embedding_profile")
    assert profile.EMBEDDING_SEARCH_INDEXES == tuple(index.name for index in INDEXES)
    tree = ast.parse((APP / "config.py").read_text(encoding="utf-8"))
    (start,) = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "initialize_clients"]
    made = [node for node in ast.walk(start) if isinstance(node, ast.DictComp) and "SearchClient(" in ast.unparse(node)]
    assert len(made) == 1 and ast.unparse(made[0].generators[0].iter) == "MANAGED_SEARCH_INDEXES"
    assert ast.unparse(made[0].key) == "index.client_key" and "index_name=index.name" in ast.unparse(made[0].value)


@pytest.mark.parametrize("index", INDEXES, ids=by_type)
def test_the_bicep_deployment_makes_it(index):
    (loop,) = [
        node for node in ast.walk(ast.parse(text("deployers/bicep/deployment_configuration.py")))
        if isinstance(node, ast.For) and ast.unparse(node.target) == "kind"
    ]
    assert index.type in ast.literal_eval(loop.iter)


@pytest.mark.parametrize("index", INDEXES, ids=by_type)
def test_the_deployment_instructions_name_its_file(index):
    for path in ("deployers/azurecli/deploy-simplechat.ps1", "deployers/terraform/ReadMe.md"):
        assert index.schema_file in text(path), path


@pytest.mark.parametrize("index", CONVERSATIONS, ids=by_type)
def test_a_conversation_index_has_a_switch_and_steps_for_another_embedding_model(index):
    assert index.setting in text("application/single_app/admin_settings_fields.py")
    for path in (
        "docs/guides/configure-ai-connections.md", "docs/explanation/features/AI_CONNECTIONS_EMBEDDINGS.md",
        "docs/admin/data-lifecycle.md",
    ):
        assert index.name in text(path), path


@pytest.mark.parametrize("index", CONVERSATIONS, ids=by_type)
def test_what_a_conversation_index_holds_cannot_be_read_back(index):
    fields = {field["name"]: field for field in json.loads(Path(index.schema_path).read_text(encoding="utf-8"))["fields"]}
    assert fields["content"]["retrievable"] is False and fields["embedding"]["retrievable"] is False


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
