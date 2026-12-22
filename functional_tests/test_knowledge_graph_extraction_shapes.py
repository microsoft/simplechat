#!/usr/bin/env python3
# test_knowledge_graph_extraction_shapes.py
"""
Functional test for the knowledge graph model extraction step.
Version: 1.0.355
Implemented in: 1.0.355

This test ensures that text units are grouped in order, that a model reply becomes entities and
relationships in the shared contract's shapes with source references to the chunks they came from,
that tokens are counted for every call, that the reply schema is built from the ontology, and that
every way a call can go wrong is a typed failure. The model call is stubbed.
"""

import json
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))
sys.path.append(str(Path(__file__).resolve().parent))

import functions_knowledge_graph_extraction as extraction  # noqa: E402
from test_support.agent_delegation import APP_ROOT, execute_functions  # noqa: E402


SELECTION = {"endpoint_id": "endpoint-1", "model_id": "model-1", "provider": "aoai"}
ONTOLOGY = {
    "entity_types": [{"name": "Organization", "description": "A company."}, {"name": "Person", "description": ""}],
    "relationship_types": [{"name": "works for", "description": "Employment."}],
}


def _units(count, text="text"):
    return [
        {"chunk_id": f"doc_{index}", "page_number": index, "text": f"{text} {index}"}
        for index in range(1, count + 1)
    ]


def _entity(number, name, units, entity_type="Person"):
    return {"id": number, "name": name, "type": entity_type, "description": f"{name}.", "source_units": units}


def _relationship(source, target, units, weight=5):
    return {"source_id": source, "target_id": target, "type": "works for", "description": "Employed.",
            "weight": weight, "source_units": units}


def _reply(entities=(), relationships=()):
    return {"entities": list(entities), "relationships": list(relationships)}


class StubClient:
    """Answers each call with the next reply: a value to send as JSON, raw text, or an error to raise."""

    def __init__(self, replies, finish_reason="stop", usage=(100, 20)):
        self.replies, self.finish_reason, self.usage, self.calls = list(replies), finish_reason, usage, []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content=content), finish_reason=self.finish_reason,
            )],
            usage=types.SimpleNamespace(prompt_tokens=self.usage[0], completion_tokens=self.usage[1]),
        )


def _with_model(client, function, *args, selection=SELECTION, settings=None, **kwargs):
    documents = types.ModuleType("functions_documents")
    documents.seen = []

    def resolve(resolved_settings, identity_context=None):
        documents.seen.append((resolved_settings, identity_context))
        return client, "deployment-1"

    documents.resolve_metadata_extraction_client = resolve
    settings = settings if settings is not None else {"enable_multi_model_endpoints": True}
    with patch.dict(sys.modules, {"functions_documents": documents}):
        result = function(*args, model_selection=selection, settings=settings, **kwargs)
    return result, documents.seen


def test_grouping_keeps_order_and_closes_at_the_size_or_the_character_cap():
    units = _units(5)
    assert extraction.group_text_units(units, 2) == [units[:2], units[2:4], units[4:]]
    assert extraction.group_text_units(units, 1) == [[unit] for unit in units]
    assert extraction.group_text_units([], 4) == []

    long_units = [{"chunk_id": str(i), "page_number": i, "text": "x" * size} for i, size in enumerate((60, 60, 300, 10))]
    groups = extraction.group_text_units(long_units, 4, max_chars=100)
    assert [[unit["chunk_id"] for unit in group] for group in groups] == [["0"], ["1"], ["2"], ["3"]]
    assert len(groups[2][0]["text"]) == 300, "a long unit is read whole, never cut"
    for size in (0, extraction.MAX_UNIT_SIZE + 1, True, "4"):
        with pytest.raises(ValueError):
            extraction.group_text_units(units, size)


def test_extraction_returns_the_contract_shapes_with_chunk_references():
    client = StubClient([
        _reply([_entity(1, "Ada  Lovelace", [1, 2, 2]), _entity(2, "Contoso", [2], "Organization")],
               [_relationship(1, 2, [2])]),
        _reply([_entity(1, "Ada Lovelace", [1])]),
    ])
    result, seen = _with_model(
        client, extraction.extract_from_text_units, _units(3), ONTOLOGY, unit_size=2,
        identity_context={"user_id": "admin"},
    )
    assert set(result) == {"entities", "relationships", "token_usage"}
    assert result["entities"][0] == {
        "local_id": "g1-e1", "name": "Ada Lovelace", "type": "Person", "description": "Ada  Lovelace.",
        "source_refs": [{"chunk_id": "doc_1", "page_number": 1}, {"chunk_id": "doc_2", "page_number": 2}],
    }
    assert result["entities"][2]["local_id"] == "g2-e1"
    assert result["entities"][2]["source_refs"] == [{"chunk_id": "doc_3", "page_number": 3}], \
        "unit numbers restart in each group, so unit 1 of the second group is the third chunk"
    assert result["relationships"] == [{
        "source_local_id": "g1-e1", "target_local_id": "g1-e2", "type": "works for",
        "description": "Employed.", "weight": 5, "source_refs": [{"chunk_id": "doc_2", "page_number": 2}],
    }]
    assert result["token_usage"] == {"prompt_tokens": 200, "completion_tokens": 40}
    resolved_settings, identity = seen[0]
    assert resolved_settings["metadata_extraction_model_selection"] == SELECTION
    assert identity == {"user_id": "admin"}


def test_the_reply_schema_is_strict_and_built_from_the_ontology():
    client = StubClient([_reply()])
    _with_model(client, extraction.extract_from_text_units, _units(1), ONTOLOGY)
    response_format = client.calls[0]["response_format"]["json_schema"]
    assert response_format["strict"] is True
    properties = response_format["schema"]["properties"]
    assert properties["entities"]["items"]["properties"]["type"]["enum"] == ["Organization", "Person"]
    assert properties["relationships"]["items"]["properties"]["type"]["enum"] == ["works for"]
    assert "Organization: A company." in client.calls[0]["messages"][0]["content"]
    assert client.calls[0]["messages"][1]["content"] == "[Unit 1]\ntext 1"


def test_items_without_a_real_source_or_end_are_left_out_and_counted():
    client = StubClient([_reply(
        [_entity(1, "Ada", [1]), _entity(2, "Nowhere", [9]), _entity(1, "Same number", [1])],
        [_relationship(1, 2, [1]), _relationship(1, 7, [1]), _relationship(1, 1, [])],
    )])
    result, _ = _with_model(client, extraction.extract_from_text_units_detailed, _units(2), ONTOLOGY)
    assert [entity["name"] for entity in result["entities"]] == ["Ada"]
    assert result["relationships"] == []
    assert (result["calls"][0]["dropped_entities"], result["calls"][0]["dropped_relationships"]) == (2, 3)


@pytest.mark.parametrize("reply, finish_reason, code", [
    ("{not json", "stop", extraction.CODE_INVALID_OUTPUT),
    ({"entities": []}, "stop", extraction.CODE_INVALID_OUTPUT),
    (_reply([_entity(1, "Ada", [1], "Planet")]), "stop", extraction.CODE_INVALID_OUTPUT),
    ('{"entities": [', "length", extraction.CODE_TRUNCATED),
    (RuntimeError("unreachable"), "stop", extraction.CODE_CALL_FAILED),
])
def test_a_failed_call_is_typed_and_a_whole_extraction_is_all_or_nothing(reply, finish_reason, code):
    client = StubClient([reply, _reply()], finish_reason)
    if finish_reason == "length":
        client.replies[1] = '{"entities": ['
    with pytest.raises(extraction.KnowledgeGraphExtractionError) as caught:
        _with_model(client, extraction.extract_from_text_units, _units(2), ONTOLOGY, unit_size=1)
    assert caught.value.code == code
    assert len(caught.value.calls) == 2, "the remaining groups are still read"
    expected_calls = 1 if isinstance(reply, Exception) else 2
    assert caught.value.token_usage["prompt_tokens"] == 100 * expected_calls, "tokens of a failed reply count"


def test_a_model_without_structured_output_stops_after_one_call():
    client = StubClient([RuntimeError("response_format is not supported"), _reply()])
    with patch.object(extraction, "is_response_format_rejection", lambda error: True):
        result, _ = _with_model(
            client, extraction.extract_from_text_units_detailed, _units(2), ONTOLOGY, unit_size=1,
        )
    assert [call["code"] for call in result["calls"]] == [extraction.CODE_STRUCTURED_OUTPUT_REJECTED]

    declared = StubClient([])
    declared._simplechat_route_policy = {"capabilities": {"structuredOutput": False}}
    result, _ = _with_model(declared, extraction.extract_from_text_units_detailed, _units(1), ONTOLOGY)
    assert [call["code"] for call in result["calls"]] == [extraction.CODE_STRUCTURED_OUTPUT_REJECTED]
    assert declared.calls == []


def test_a_model_nobody_chose_is_never_used():
    for selection in ({}, {"model_id": "model-1"}, None):
        with pytest.raises(extraction.KnowledgeGraphExtractionError) as caught:
            _with_model(StubClient([]), extraction.extract_from_text_units, _units(1), ONTOLOGY, selection=selection)
        assert caught.value.code == extraction.CODE_MODEL_UNAVAILABLE
    _, seen = _with_model(
        StubClient([_reply()]), extraction.extract_from_text_units, _units(1), ONTOLOGY,
        selection={"model_id": "legacy-deployment"}, settings={"enable_multi_model_endpoints": False},
    )
    assert seen[0][0]["metadata_extraction_model"] == "legacy-deployment"


@pytest.mark.parametrize("settings, endpoint_id, model_id", [
    ({"enable_multi_model_endpoints": True, "knowledge_graph_extraction_model_selection": SELECTION},
     "endpoint-1", "model-1"),
    ({"enable_multi_model_endpoints": False, "knowledge_graph_extraction_model": "gpt-classic"}, "", "gpt-classic"),
    ({"enable_multi_model_endpoints": True, "knowledge_graph_extraction_model": "gpt-classic"}, None, None),
    ({"enable_multi_model_endpoints": False}, None, None),
])
def test_the_admins_saved_choice_is_accepted_as_the_settings_helper_returns_it(settings, endpoint_id, model_id):
    helper = "get_knowledge_graph_extraction_model_selection"
    namespace = {}
    execute_functions(APP_ROOT / "functions_knowledge_graph_settings.py", {helper}, namespace)
    selection = namespace[helper](settings)
    client = StubClient([_reply()])
    if model_id is None:
        with pytest.raises(extraction.KnowledgeGraphExtractionError) as caught:
            _with_model(client, extraction.extract_from_text_units, _units(1), ONTOLOGY,
                        selection=selection, settings=settings)
        assert caught.value.code == extraction.CODE_MODEL_UNAVAILABLE
        assert client.calls == []
        return
    _, seen = _with_model(client, extraction.extract_from_text_units, _units(1), ONTOLOGY,
                          selection=selection, settings=settings)
    assert seen[0][0]["metadata_extraction_model"] == model_id
    assert seen[0][0]["metadata_extraction_model_selection"]["endpoint_id"] == endpoint_id


def test_the_ontology_proposal_has_the_contract_shape():
    client = StubClient([{
        "entity_types": [{"name": " Person ", "description": "Someone."}, {"name": "person", "description": "Again."}],
        "relationship_types": [{"name": "works for", "description": "Employment."}],
    }])
    ontology, _ = _with_model(client, extraction.propose_ontology, ["one", "", "two"])
    assert ontology == {
        "entity_types": [{"name": "Person", "description": "Someone."}],
        "relationship_types": [{"name": "works for", "description": "Employment."}],
        "origin": "proposed",
    }
    assert client.calls[0]["messages"][1]["content"] == "[Sample 1]\none\n\n[Sample 2]\ntwo"

    empty = StubClient([{"entity_types": [], "relationship_types": []}])
    with pytest.raises(extraction.KnowledgeGraphExtractionError) as caught:
        _with_model(empty, extraction.propose_ontology, ["one"])
    assert caught.value.code == extraction.CODE_INVALID_OUTPUT
    with pytest.raises(extraction.KnowledgeGraphExtractionError) as caught:
        _with_model(StubClient([]), extraction.propose_ontology, ["  "])
    assert caught.value.code == extraction.CODE_NO_TEXT


@pytest.mark.parametrize("scope_type, expected", [
    ("personal", ("owner", None, None)), ("group", ("admin", "owner", None)), ("public", ("admin", None, "owner")),
])
def test_text_units_come_from_the_scopes_own_index(scope_type, expected):
    documents = types.ModuleType("functions_documents")
    seen = []

    def get_ordered_document_chunks(document_id, user_id, group_id=None, public_workspace_id=None):
        seen.append((user_id, group_id, public_workspace_id))
        return [
            {"id": "doc_1", "chunk_id": "1", "page_number": 1, "chunk_text": "first"},
            {"id": "doc_2", "chunk_id": "2", "page_number": 2, "chunk_text": "  "},
        ]

    documents.get_ordered_document_chunks = get_ordered_document_chunks
    with patch.dict(sys.modules, {"functions_documents": documents}):
        units = extraction.load_document_text_units("doc", scope_type=scope_type, scope_id="owner", user_id="admin")
    assert units == [{"chunk_id": "doc_1", "page_number": 1, "text": "first"}]
    assert seen == [expected]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
