#!/usr/bin/env python3
# test_knowledge_graph_media_and_schemas.py
"""
Functional test for images, audio, video and XML schemas in the knowledge graph.
Version: 1.0.452
Implemented in: 1.0.396

This test ensures that each of these file types goes through the ordinary job, cache, build and
publish path with the right source documents, that an XML schema costs no model call, and that a
file with nothing to read is left out with a reason.
"""

import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_extraction as extraction
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_sources as sources
import functions_knowledge_graph_store as store
from config import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, SCHEMA_EXTENSIONS, VIDEO_EXTENSIONS
from functions_xsd_schema import inspect_xsd_bytes, summarize_xsd_inspection
from test_support.agent_delegation import execute_functions
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

ADA = "Ada | Person | Engineer"
CONTOSO = "Contoso | Company | Maker"
WORKS = "Ada > works_for > Contoso"
BASE_FIELDS = {"id", "chunk_text", "page_number", "chunk_sequence"}


@pytest.fixture
def world(monkeypatch):
    """The graph installation, with the real chunk loader over rows as each file type indexes them."""
    world = World(monkeypatch)
    world.rows, world.requested = {}, []

    def get_ordered_document_chunks(document_id, user_id, group_id=None, public_workspace_id=None, *, extra_fields=()):
        world.requested.append((document_id, tuple(extra_fields)))
        # As in the application, only the fields that were asked for come back.
        return [
            {name: value for name, value in row.items() if name in BASE_FIELDS or name in extra_fields}
            for row in world.rows.get(document_id, [])
        ]

    documents = types.ModuleType("functions_documents")
    documents.get_ordered_document_chunks = get_ordered_document_chunks
    monkeypatch.setitem(sys.modules, "functions_documents", documents)
    monkeypatch.setattr(jobs, "load_document_text_units", extraction.load_document_text_units)
    return world


def upload(world, document_id, file_name, rows, **fields):
    world.rows[document_id] = rows
    world.upload(document_id, file_name=file_name, **{"num_chunks": len(rows), **fields})


def page(document_id, number, text):
    return {"id": f"{document_id}_{number}", "chunk_text": text, "page_number": number, "chunk_sequence": number}


def video_row(document_id, seconds, text, shown=""):
    return {
        "id": f"{document_id}_{seconds}", "chunk_text": text, "video_ocr_chunk_text": shown, "page_number": None,
        "start_time": f"00:{seconds // 60:02d}:{seconds % 60:02d}.000", "chunk_sequence": seconds,
    }


def schema_fields(xsd, path):
    """What the upload pipeline stores for this schema, from its own inspection."""
    found = inspect_xsd_bytes(xsd.encode("utf-8"), path)
    return summarize_xsd_inspection(found), {
        "xsd_logical_path": found["logical_path"], "xsd_target_namespace": found["target_namespace"],
        "xsd_global_elements": found["global_elements"], "xsd_global_types": found["global_types"],
        "xsd_dependencies": found["dependencies"],
    }


def upload_schema(world, document_id, path, body="", *, namespace=None, **fields):
    target = f' targetNamespace="{namespace}"' if namespace else ""
    summary, stored = schema_fields(
        f'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"{target}>{body}</xs:schema>', path,
    )
    upload(world, document_id, path.rsplit("/", 1)[-1], [page(document_id, 1, summary)], **stored, **fields)


def status(world, document_id):
    document = world.document(document_id)
    return document["graph_status"], document["graph_reason"]


@pytest.mark.parametrize("file_name", ["scan.png", "photo.HEIC", "call.mp3"])
def test_images_and_audio_are_read_from_their_chunks(world, file_name):
    upload(world, "m1", file_name, [page("m1", 1, f"{ADA}\n{CONTOSO}"), page("m1", 2, f"{ADA}\n{CONTOSO}\n{WORKS}")])
    world.run()
    nodes, edges = world.graph()
    assert nodes["Ada"]["source_document_ids"] == ["m1"]
    assert nodes["Ada"]["source_refs"][0] == {"document_id": "m1", "chunk_id": "m1_1", "page_number": 1}
    works = edges[("Ada", "works_for", "Contoso")]
    assert (works["source_document_ids"], works["source_refs"][0]["chunk_id"]) == (["m1"], "m1_2")
    assert status(world, "m1") == ("in_graph", None)
    asked = {tuple(fields) for _, fields in world.requested}
    assert asked == {("start_time",) if file_name.endswith("mp3") else ()}, "Only a recording asks for more fields."


def test_audio_keeps_the_time_where_a_stretch_starts(world):
    """One transcribed before its times were kept still joins the graph, without them."""
    upload(world, "a1", "call.mp3", [
        {**page("a1", 1, ADA), "start_time": "00:00:01.500"}, {**page("a1", 2, CONTOSO), "start_time": "00:09:00.250"},
    ])
    upload(world, "a2", "older.wav", [{**page("a2", 1, ADA), "start_time": None}])
    world.run()
    nodes, _ = world.graph()
    assert nodes["Ada"]["source_refs"] == [
        {"document_id": "a1", "chunk_id": "a1_1", "page_number": 1, "start_seconds": 1},
        {"document_id": "a2", "chunk_id": "a2_1", "page_number": 1},
    ]
    assert nodes["Contoso"]["source_refs"][0]["start_seconds"] == 540


def test_a_video_keeps_the_time_and_the_text_on_screen(world):
    upload(world, "v1", "demo.mp4", [
        video_row("v1", 0, ADA), video_row("v1", 90, "Nobody is named here", shown=CONTOSO),
    ])
    world.run()
    nodes, _ = world.graph()
    assert nodes["Ada"]["source_refs"] == [
        {"document_id": "v1", "chunk_id": "v1_0", "page_number": None, "start_seconds": 0},
    ]
    assert "Contoso" not in nodes, "The scripted model reads whole lines, and the label is on this one."
    read = next(content for name, content in world.model.calls if name == "knowledge_graph_extraction")
    assert f"Nobody is named here\n\nVisual text: {CONTOSO}" in read


@pytest.mark.parametrize("row, expected", [
    (video_row("v", 90, "Said", "Shown"), {"text": "Said\n\nVisual text: Shown", "start_seconds": 90}),
    (video_row("v", 0, "Visual text: Shown. Topics: Tax", "Shown"),
     {"text": "Visual text: Shown. Topics: Tax", "start_seconds": 0}),
    ({**video_row("v", 0, "Said"), "start_time": "01:02:03.500"}, {"text": "Said", "start_seconds": 3723}),
    ({**video_row("v", 0, "Said"), "start_time": None}, {"text": "Said"}),
])
def test_one_stretch_of_a_video_as_text(row, expected):
    unit = sources.build_recording_text_unit(row)
    assert {key: value for key, value in unit.items() if key not in ("chunk_id", "page_number")} == expected


ORDERS = (
    '<xs:include schemaLocation="types.xsd"/>'
    '<xs:import namespace="urn:shared" schemaLocation="../shared/party.xsd"/>'
    '<xs:import namespace="urn:far" schemaLocation="https://example.com/far.xsd"/>'
    '<xs:element name="Order" type="xs:string"/>'
    '<xs:complexType name="Line"><xs:sequence/></xs:complexType>'
)


def test_a_schema_joins_the_graph_without_a_model(world):
    upload_schema(world, "s1", "sales/orders.xsd", ORDERS, namespace="urn:sales")
    world.run()
    nodes, edges = world.graph()
    assert world.model.calls == [], "Not even an ontology is asked for."
    assert {entry["additional_context"]["step"] for entry in world.tokens} == {"embed_entities"}
    kinds = {name: node["entity_type"] for name, node in nodes.items() if node["node_kind"] == "entity"}
    assert kinds == {
        "sales/orders.xsd": "XML schema", "sales/types.xsd": "XML schema", "shared/party.xsd": "XML schema",
        "https://example.com/far.xsd": "XML schema", "Order": "XML element", "Line": "XML type",
        "urn:sales": "XML namespace", "urn:shared": "XML namespace", "urn:far": "XML namespace",
    }
    assert {edge for edge in edges if edge[1] != "mentioned_in"} == {
        ("sales/orders.xsd", "has_target_namespace", "urn:sales"),
        ("sales/orders.xsd", "declares_element", "Order"), ("sales/orders.xsd", "declares_type", "Line"),
        ("sales/orders.xsd", "includes", "sales/types.xsd"), ("sales/orders.xsd", "imports", "shared/party.xsd"),
        ("sales/orders.xsd", "imports", "https://example.com/far.xsd"),
        ("sales/orders.xsd", "imports_namespace", "urn:shared"), ("sales/orders.xsd", "imports_namespace", "urn:far"),
    }
    assert all(item["source_document_ids"] == ["s1"] for item in [*nodes.values(), *edges.values()])
    assert nodes["Order"]["source_refs"] == [{"document_id": "s1", "chunk_id": "s1_1", "page_number": 1}]
    assert status(world, "s1") == ("in_graph", None)


def test_schemas_that_refer_to_each_other_are_connected(world):
    upload_schema(world, "s1", "sales/orders.xsd", ORDERS, namespace="urn:sales")
    upload_schema(world, "s2", "shared/party.xsd", '<xs:element name="Party"/>', namespace="urn:shared")
    world.run()
    nodes, edges = world.graph()
    assert sorted(nodes["shared/party.xsd"]["source_document_ids"]) == ["s1", "s2"]
    assert edges[("sales/orders.xsd", "imports", "shared/party.xsd")]["source_document_ids"] == ["s1"]
    assert edges[("shared/party.xsd", "declares_element", "Party")]["source_document_ids"] == ["s2"]


def test_a_name_is_the_same_only_in_the_same_namespace_and_spelling(world):
    upload_schema(world, "s1", "a.xsd", '<xs:element name="Order"/><xs:element name="order"/>', namespace="urn:a")
    upload_schema(world, "s2", "b.xsd", '<xs:element name="Order"/>', namespace="urn:b")
    upload_schema(world, "s3", "c.xsd", '<xs:element name="Order"/>', namespace="urn:a")
    world.run()
    graph_key = store.get_published_graph_key(SCOPE)
    found = sorted(
        (item["name"], sorted(item["source_document_ids"])) for (key, _), item in world.elements.items.items()
        if key == graph_key and item.get("entity_type") == "XML element"
    )
    assert found == [("Order", ["s1", "s3"]), ("Order", ["s2"]), ("order", ["s1"])]


def test_the_model_is_never_asked_to_merge_what_a_schema_declares(world):
    world.model.same = {frozenset(("Ada", "Order")), frozenset(("Ada", "Ada Lovelace"))}
    upload_schema(world, "s1", "a.xsd", '<xs:element name="Order"/>', namespace="urn:a")
    upload(world, "d1", "d1.pdf", [page("d1", 1, f"{ADA}\nAda Lovelace | Person | Wrote it")])
    world.run()
    nodes, _ = world.graph()
    merges = [content for name, content in world.model.calls if name == "knowledge_graph_merges"]
    assert merges and not any("Order" in content for content in merges)
    assert "Order" in nodes and nodes["Order"]["attributes"]["structural"] is True
    assert ("Ada" in nodes) != ("Ada Lovelace" in nodes), "The other two are still merged."


def test_a_schema_is_not_part_of_the_ontology_sample(world):
    upload_schema(world, "s1", "a.xsd", '<xs:element name="Order"/>', namespace="urn:a")
    upload(world, "d1", "d1.pdf", [page("d1", 1, ADA)])
    world.run()
    sample = next(content for name, content in world.model.calls if name == "knowledge_graph_ontology")
    assert "Ada" in sample and "Order" not in sample


def test_an_unchanged_file_is_not_read_again_and_a_changed_schema_is(world):
    upload(world, "v1", "demo.mp4", [video_row("v1", 0, ADA)])
    upload_schema(world, "s1", "a.xsd", '<xs:element name="Order"/>', namespace="urn:a")
    world.run()
    calls = world.model.count("knowledge_graph_extraction")
    saved = [entry for entry in world.activity if entry[0] == "knowledge_graph_extraction"]
    queue.notify_scope_enabled("group", GROUP, USER)
    world.run()
    assert world.model.count("knowledge_graph_extraction") == calls == 1
    assert [entry for entry in world.activity if entry[0] == "knowledge_graph_extraction"] == saved

    upload_schema(world, "s1", "a.xsd", '<xs:element name="Invoice"/>', namespace="urn:a")
    world.run()
    nodes, _ = world.graph()
    assert "Invoice" in nodes and "Order" not in nodes
    assert len({revision for (source, _), item in world.extractions.items.items() if source == "s1"
                for revision in [item["source_revision"]]}) == 1, "The earlier reading is deleted."


@pytest.mark.parametrize("file_name, reason", [
    ("blank.png", "No text or description of this image is available."),
    ("silence.wav", "No speech was found in this recording."),
    ("empty.mp4", "No speech, on-screen text or other content was found in this video."),
    ("empty.pdf", "No text was found in this file."),
])
def test_a_file_with_nothing_to_read_says_so(world, file_name, reason):
    upload(world, "d1", "d1.pdf", [page("d1", 1, ADA)])
    upload(world, "m1", file_name, [])
    world.run()
    assert status(world, "m1") == ("not_included", reason), "The build that follows must keep the reason."
    assert status(world, "d1") == ("in_graph", None)


def test_a_schema_that_declares_nothing_says_so(world):
    upload_schema(world, "s1", "empty.xsd", namespace="urn:a")
    world.run()
    assert status(world, "s1") == (
        "not_included", "This schema declares no global elements or types and refers to no other schema.",
    )
    assert world.model.calls == []


def test_chunks_that_are_not_searchable_yet_are_not_taken_for_an_empty_file(world):
    upload(world, "s1", "a.xsd", [], num_chunks=1, xsd_global_elements=["Order"], xsd_logical_path="a.xsd")
    job = jobs.claim_due_jobs(1)[0]
    jobs.run_graph_job(job)
    assert world.job(store.JOB_EXTRACT_SOURCE, "s1")["status"] == "queued"


def test_the_reason_goes_when_the_file_can_be_read(world):
    upload(world, "m1", "photo.png", [])
    world.run()
    assert world.document("m1")["graph_reason"]
    upload(world, "m1", "photo.png", [page("m1", 1, ADA)])
    world.run()
    assert status(world, "m1") == ("in_graph", None)


def test_the_schema_tab_lists_what_schemas_brought_in(world, monkeypatch):
    upload(world, "d1", "d1.pdf", [page("d1", 1, ADA)])
    world.run()

    def read():
        graph = types.SimpleNamespace(
            scope_key=SCOPE, graph_key=store.get_published_graph_key(SCOPE), denied_document_ids=[], documents={},
        )
        monkeypatch.setattr(reads, "open_published_graph", lambda *args: graph)
        return reads.read_graph_schema(USER, "group", GROUP)

    assert [entry["name"] for entry in read()["entity_types"]] == ["Person", "Company"]
    upload_schema(world, "s1", "a.xsd", '<xs:element name="Order"/>', namespace="urn:a")
    world.run()
    schema = read()
    assert {entry["name"]: entry["count"] for entry in schema["entity_types"]} == {
        "Person": 1, "Company": 0, "XML schema": 1, "XML element": 1, "XML namespace": 1,
    }
    assert {entry["name"] for entry in schema["relationship_types"]} == {
        "works_for", "owns", "declares_element", "has_target_namespace",
    }


def test_the_chunk_reader_returns_extra_fields_only_when_asked():
    asked = []

    def search(**kwargs):
        asked.append(kwargs["select"].split(","))
        row = {**video_row("v1", 30, "Said", "Shown"), "document_id": "v1", "user_id": USER}
        return [{name: value for name, value in row.items() if name in asked[-1]}]

    namespace = {
        "get_document_record": lambda **kwargs: {"id": "v1", "user_id": USER},
        "assert_document_available": lambda document, *args: document,
        "assert_document_chunks_available": lambda chunks, *args, **kwargs: chunks,
        "_get_search_client": lambda **kwargs: types.SimpleNamespace(search=search),
        "_safe_int": lambda value: int(value or 0),
    }
    execute_functions(
        ROOT / "application" / "single_app" / "functions_documents.py", {"get_ordered_document_chunks"}, namespace,
    )
    read = namespace["get_ordered_document_chunks"]
    plain, = read("v1", USER)
    video, = read("v1", USER, extra_fields=sources.VIDEO_CHUNK_FIELDS)
    assert set(asked[1]) - set(asked[0]) == set(sources.VIDEO_CHUNK_FIELDS)
    assert not set(sources.VIDEO_CHUNK_FIELDS) & set(plain)
    assert (video["start_time"], video["video_ocr_chunk_text"]) == ("00:00:30.000", "Shown")


def test_every_media_and_schema_extension_is_held():
    for extension in IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | VIDEO_EXTENSIONS | SCHEMA_EXTENSIONS:
        assert queue.is_graph_document_type(f"file.{extension}"), extension


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
